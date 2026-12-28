from dataclasses import dataclass
from http import HTTPStatus
import json
import asyncio, threading, logging
from typing import List, Dict, Optional
from modules.intravision.core import System, DeviceBase, ServiceBase, SystemUpdateEvent, DeviceUpdateEvent, ServiceUpdateEvent
from modules.libraries import websockets_api

_ws = websockets_api()
serve = _ws.serve
ServerConnection = _ws.ServerConnection
Request = _ws.Request
ConnectionClosed = _ws.ConnectionClosed

@dataclass
class WebsocketMessage:
    Event: str
    Data: any
    SystemID: str

    def reprJSON(self) -> Dict:
        d = {k: v for k, v in self.__dict__.items()}.copy()
        for key, value in self.__class__.__dict__.items():
            if isinstance(value, property):
                d[key] = getattr(self, key)
        return d
    
    def __repr__(self):
        return str(self.reprJSON())

class ComplexEncoder(json.JSONEncoder):
    def default(self, obj):
        if hasattr(obj,'reprJSON'):
            return obj.reprJSON()
        else:
            return json.JSONEncoder.default(self, obj)
    
class WebsocketMessageEncoder(json.JSONEncoder):
    @classmethod
    def deserialize_websocket_message(cls, jdict: Dict):
        if 'SystemID' in jdict:
            # Only known fields are passed through so a client that sends an extra
            # key does not raise TypeError and tear down the connection handler.
            known = {field: jdict[field] for field in ('Event', 'Data', 'SystemID') if field in jdict}
            message = WebsocketMessage(**known)
            return message
        else:
            return jdict

class WebsocketClient:
    def __init__(self, server_connection: ServerConnection, system_id: str) -> None:
        self.server_connection = server_connection
        self.system_id = system_id

    @property
    def connection_id(self) -> str:
        """The id of the websocket this client is bound to."""
        return self.server_connection.id

class WebsocketService(ServiceBase):
    """A websocket server to provide communications from an Intravision front end to devices within a system."""

    def __init__(self, name):
        self._systems: List[System] = []
        self._clients: List[WebsocketClient] = []
        self._subscribed_devices: List[DeviceBase] = []
        self._subscribed_services: List[ServiceBase] = []
        # Guards _systems, _clients, _subscribed_* and _pending. Never held across an await.
        self._lock = threading.Lock()
        self._pending: set = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stopping: Optional[threading.Event] = None
        self.host = ""
        self.port = 50555
        self.behaviour = self.intravision_control_behaviour
        self.quiet_logger = logging.getLogger("Quiet")
        self.quiet_logger.setLevel(logging.WARNING)
        super().__init__(name)

    def shutdown(self, timeout: float = 5.0) -> bool:
        """Stops the websocket server, disconnecting all active sessions.

        The serving thread is joined and its event loop closed, so the service
        can be started again afterwards.
        """
        stopping = self._stopping
        thread = self._thread
        if stopping is None or thread is None:
            return False
        stopping.set()
        thread.join(timeout)
        if thread.is_alive():
            logging.warning(f'Websocket server on port {self.port} did not stop within {timeout}s')
            return False
        with self._lock:
            self._clients.clear()
            self._pending.clear()
        self._thread = None
        return True

    def start(self) -> None:
        """Starts the websocket server on host and port specified within the WebsocketService object."""
        thread = self._thread
        if thread is not None and thread.is_alive():
            logging.debug(f'Websocket server on port {self.port} is already running')
            return
        self._stopping = threading.Event()
        self._thread = threading.Thread(
            target=self._start_loop, daemon=True, name=f'WebsocketService-{self.name}')
        self._thread.start()

    def register_system(self, system: System) -> None:
        with self._lock:
            if system in self._systems:
                logging.debug(f'System {system.name} is already registered')
                return
            self._systems.append(system)
        self._subscribe_system(system)

    def unregister_system(self, system: System) -> None:
        with self._lock:
            if system not in self._systems:
                logging.info(f'System {system.name} cannot be removed as it is not currently registered')
                return
            self._systems.remove(system)
            remaining_devices = [device for other in self._systems for device in other.devices]
            remaining_services = [service for other in self._systems for service in other.services]
            orphaned_devices = [device for device in self._subscribed_devices if device not in remaining_devices]
            orphaned_services = [service for service in self._subscribed_services if service not in remaining_services]
            self._subscribed_devices = [device for device in self._subscribed_devices if device in remaining_devices]
            self._subscribed_services = [service for service in self._subscribed_services if service in remaining_services]
            self._clients = [client for client in self._clients if client.system_id != system.id]
        # Handlers are detached outside the lock so a subscription callback cannot deadlock.
        if system.system_update.contains(self._handle_system_update):
            system.system_update -= self._handle_system_update
        for device in orphaned_devices:
            if device.device_update.contains(self._handle_device_update):
                device.device_update -= self._handle_device_update
        for service in orphaned_services:
            if service.service_update.contains(self._handle_service_update):
                service.service_update -= self._handle_service_update

    def _subscribe_system(self, system: System) -> None:
        if not system.system_update.contains(self._handle_system_update):
            system.system_update += self._handle_system_update
        for device in list(system.devices):
            self._subscribe_device(device)
        for service in list(system.services):
            self._subscribe_service(service)

    def _subscribe_device(self, device: DeviceBase) -> None:
        with self._lock:
            if device in self._subscribed_devices:
                return
            self._subscribed_devices.append(device)
        if not device.device_update.contains(self._handle_device_update):
            device.device_update += self._handle_device_update

    def _subscribe_service(self, service: ServiceBase) -> None:
        with self._lock:
            if service in self._subscribed_services:
                return
            self._subscribed_services.append(service)
        if not service.service_update.contains(self._handle_service_update):
            service.service_update += self._handle_service_update

    def _clients_for(self, predicate) -> List[WebsocketClient]:
        """Snapshot of the client list so handlers never iterate a mutating list."""
        with self._lock:
            return [client for client in self._clients if predicate(client)]

    def _handle_system_update(self, sender: System, args: SystemUpdateEvent) -> None:  
        self._subscribe_system(args.system)
        for client in self._clients_for(lambda client: client.system_id == args.system.id):
            self._dispatch(client, WebsocketMessage('Initialisation', args.system, client.system_id))

    def _handle_device_update(self, sender: DeviceBase, args: DeviceUpdateEvent) -> None:
        clients = self._clients_for(
            lambda client: any(client.system_id == system.id for system in self._systems if args.device in system.devices))
        for client in clients:
            self._dispatch(client, WebsocketMessage('DeviceUpdate', args.device, client.system_id))

    def _handle_service_update(self, sender: ServiceBase, args: ServiceUpdateEvent) -> None:
        clients = self._clients_for(
            lambda client: any(client.system_id == system.id for system in self._systems if args.service in system.services))
        for client in clients:
            self._dispatch(client, WebsocketMessage('ServiceUpdate', args.service, client.system_id))

    def _dispatch(self, client: WebsocketClient, message: WebsocketMessage) -> None:
        """Schedules a send on the server's own event loop from any thread.

        A ServerConnection belongs to the loop that is serving it, so it may only
        be written to from that loop. asyncio.run() builds a foreign loop and
        corrupts the connection.
        """
        loop = self._loop
        if loop is None:
            logging.debug(f'Server is not running, dropping {message.Event} to {client.connection_id}')
            return
        try:
            future = asyncio.run_coroutine_threadsafe(self._send_event(client, message), loop)
        except RuntimeError:
            # The loop closed between the check and the call, so the client is gone.
            self._remove_client(client)
            return
        with self._lock:
            self._pending.add(future)
        future.add_done_callback(self._log_send_result)

    def _log_send_result(self, future) -> None:
        with self._lock:
            self._pending.discard(future)
        if future.cancelled():
            return
        error = future.exception()
        if error is not None:
            logging.error(f'Unhandled error while sending message: {error}')

    async def _send_event(self, client: WebsocketClient, message: WebsocketMessage) -> None:
        try:
            payload = json.dumps(message, cls=ComplexEncoder)
        except (TypeError, ValueError) as error:
            logging.error(f'Failed to serialise {message.Event} message: {error}')
            return
        try:
            await client.server_connection.send(payload)
            logging.debug(f'Sending to {client.connection_id}: {message}')
        except ConnectionClosed:
            logging.info(f'Client {client.connection_id} disconnected before receiving {message.Event}')
            self._remove_client(client)

    def _remove_client(self, client: WebsocketClient) -> None:
        with self._lock:
            self._clients = [entry for entry in self._clients if entry is not client]

    def _remove_clients_for_connection(self, websocket: ServerConnection) -> None:
        with self._lock:
            self._clients = [client for client in self._clients if client.server_connection is not websocket]

    def _start_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._listen())
        except Exception as error:
            logging.error(f'Websocket server on port {self.port} stopped unexpectedly: {error}')
        finally:
            self._loop = None
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()
    
    async def _process_request(self, connection: ServerConnection, request: Request):
        request_headers = request.headers
        path = request.path
        if request_headers.get("Connection", None) == "Upgrade":
            return None
        if path == "/Systems":
           return connection.respond(HTTPStatus.OK, json.dumps(self._systems, cls=ComplexEncoder))
        return connection.respond(HTTPStatus.NOT_FOUND, "Path not found")

    async def _listen(self) -> None:
        stopping = self._stopping
        logging.info(f'Websocket server started on port {self.port}')
        async with serve(self.behaviour, self.host, self.port, process_request = self._process_request, logger=self.quiet_logger):
            # Blocks the executor thread, not the event loop, until shutdown() sets the flag.
            await asyncio.get_running_loop().run_in_executor(None, stopping.wait)
        logging.info(f'Websocket on port {self.port} stopped')

    async def intravision_control_behaviour(self, websocket: ServerConnection) -> None:
        logging.info(f'{websocket.id} Connected from {websocket.remote_address}')
        try:
            async for message in websocket:
                logging.debug(f'Received from {websocket.id}: {message}')
                message: WebsocketMessage = json.loads(message, object_hook=WebsocketMessageEncoder.deserialize_websocket_message)
                system = self._system_for_id(message.SystemID)
                if system is None:
                    logging.error(f'System does not exist: {message.SystemID}')
                else:
                    match message.Event:
                        case "Initialise":
                            client = WebsocketClient(websocket, system.id)
                            with self._lock:
                                already_registered = any(
                                    existing.connection_id == client.connection_id and existing.system_id == client.system_id
                                    for existing in self._clients)
                                if not already_registered:
                                    self._clients.append(client)
                            if not already_registered:
                                await self._send_event(client, WebsocketMessage("Initialisation", system, system.id))
                                logging.debug(f'Client {websocket.id} registered to System {system.id}')
                        case _:
                            logging.error(f'Websocket failed to get event: {message.Event}')
        except ConnectionClosed:
            logging.info(f'{websocket.id} closed the connection')
        finally:
            self._remove_clients_for_connection(websocket)
            logging.info(f'{websocket.id} Disconnected')

    def _system_for_id(self, system_id: str) -> Optional[System]:
        with self._lock:
            return next((system for system in self._systems if system.id == system_id), None)

            """
                switch (message?.Event)
                {
                    case "Initialise":
                        InitialiseClient(system, e.Client);
                        break;
                    case "SetPower":
                        var powerMessage = (WebsocketBoolMessage)message;
                        SetSystemPower(system, powerMessage.Data);
                        break;
                    case "ControlDevice":
                        var deviceControlMessage = (WebsocketControlMessage)message;
                        ControlDevice(system, deviceControlMessage.Data);
                        break;
                    case "ControlService":
                        var serviceControlMessage = (WebsocketControlMessage)message;
                        ControlService(system, serviceControlMessage.Data);
                        break;
                    case "Error":
                        Log.Logger.Error("Failed to parse {data}", data);
                        break;
                }
            }"""

        
    async def echo_behaviour(self, websocket: ServerConnection) -> None:
        """Default echo websocket behaviour for testing."""
        logging.info(f'{websocket.id} Connected from {websocket.remote_address}')
        async for message in websocket:
            await websocket.send(message)
        logging.info(f'{websocket.id} Disconnected')
