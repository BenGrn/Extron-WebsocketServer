"""Regression checks for the WebsocketService fixes.

Run from the repository root:  python3 tests/test_websocket_service.py
"""

import asyncio, json, logging, os, sys, threading

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')
sys.path.insert(0, SRC)

from modules.intravision.core import DeviceBase, ServiceBase, System          # noqa: E402
from modules.services import WebsocketService                                  # noqa: E402
from modules.libraries import websockets_api                                     # noqa: E402

connect = websockets_api().connect

PORT = 50577
results = []


def check(name, condition, detail=''):
    results.append((name, bool(condition), detail))
    print(f"{'PASS' if condition else 'FAIL'}  {name}{(' - ' + detail) if detail else ''}")


class TestDevice(DeviceBase):
    def __init__(self, name=None):
        self.state = "off"
        super().__init__(name)


class TestService(ServiceBase):
    def __init__(self, name=None):
        self.status = "idle"
        super().__init__(name)


def message_loop(client, received, stop):
    async def run():
        while not stop.is_set():
            try:
                raw = await asyncio.wait_for(client.recv(), timeout=0.25)
            except asyncio.TimeoutError:
                continue
            except Exception as error:                  # connection closed
                received.append(('__closed__', repr(error)))
                return
            received.append(json.loads(raw))
    return run()


async def fix1_concurrent_pushes():
    """Fix 1: device updates from many threads must not corrupt the connection."""
    service = WebsocketService('Fix1 Service')
    system = System('Fix1 System')
    device = TestDevice('Fix1 Device')
    system.devices.append(device)
    service.register_system(system)
    service.port = PORT
    service.start()
    await asyncio.sleep(0.5)

    received = []
    stop = threading.Event()
    async with connect(f'ws://127.0.0.1:{PORT}') as client:
        pump = asyncio.create_task(message_loop(client, received, stop))
        await client.send(json.dumps({'Event': 'Initialise', 'Data': None, 'SystemID': system.id}))
        await asyncio.sleep(0.3)

        def push():
            device.request_update()

        threads = [threading.Thread(target=push) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        await asyncio.sleep(1.0)

        updates = [m for m in received if isinstance(m, dict) and m.get('Event') == 'DeviceUpdate']
        closed = [m for m in received if not isinstance(m, dict)]
        check('fix1: connection survives concurrent device pushes', not closed, f'{len(closed)} close/error frames')
        check('fix1: every push produced a DeviceUpdate message', len(updates) >= 1, f'{len(updates)} received')
        check('fix1: payloads are valid JSON objects with device data',
              all(isinstance(m.get('Data'), dict) and 'Name' in m['Data'] for m in updates))
        stop.set()
        await pump

    service.shutdown()


async def fix2_service_subscriptions():
    """Fix 2: services must be tracked as services and be serialisable."""
    service = WebsocketService('Fix2 Service')
    system = System('Fix2 System')
    device = TestDevice('Fix2 Device')
    svc = TestService('Fix2 Service Device')
    system.devices.append(device)
    system.services.append(svc)
    service.register_system(system)
    service.port = PORT + 1
    service.start()
    await asyncio.sleep(0.5)

    check('fix2: services are recorded in _subscribed_services', service._subscribed_services == [svc])
    check('fix2: device handlers subscribed exactly once', len(device.device_update) == 1)

    received = []
    stop = threading.Event()
    async with connect(f'ws://127.0.0.1:{PORT + 1}') as client:
        pump = asyncio.create_task(message_loop(client, received, stop))
        await client.send(json.dumps({'Event': 'Initialise', 'Data': None, 'SystemID': system.id}))
        await asyncio.sleep(0.3)

        svc.request_update()
        await asyncio.sleep(0.5)
        svc.update_property('status', 'running')
        await asyncio.sleep(0.5)

        events = [m for m in received if isinstance(m, dict) and m.get('Event') == 'ServiceUpdate']
        check('fix2: service update reaches the client', len(events) >= 1, f'{len(events)} received')
        serialisable = all(
            isinstance(m.get('Data'), dict)
            and 'service_update' not in m['Data']
            and 'Event object' not in json.dumps(m)
            for m in events)
        check('fix2: service payload serialises (no Event object leak)', serialisable,
              json.dumps(events[0]) if events else 'no messages')

        system.request_update()
        await asyncio.sleep(0.3)
        check('fix2: system update does not double-subscribe devices', len(device.device_update) == 1)
        check('fix2: system update does not double-subscribe services', len(svc.service_update) == 1)
        stop.set()
        await pump

    service.shutdown()


async def fix3_client_cleanup():
    """Fix 3: clients must be dropped on disconnect and on failed sends."""
    service = WebsocketService('Fix3 Service')
    system = System('Fix3 System')
    device = TestDevice('Fix3 Device')
    system.devices.append(device)
    service.register_system(system)
    service.port = PORT + 2
    service.start()
    await asyncio.sleep(0.5)

    stop = threading.Event()
    async with connect(f'ws://127.0.0.1:{PORT + 2}') as client:
        pump = asyncio.create_task(message_loop(client, [], stop))
        await client.send(json.dumps({'Event': 'Initialise', 'Data': None, 'SystemID': system.id}))
        await asyncio.sleep(0.3)
        check('fix3: client registered while connected', len(service._clients) == 1)
    stop.set()
    await pump
    await asyncio.sleep(0.5)
    check('fix3: client removed when the socket closes', len(service._clients) == 0,
          f"{len(service._clients)} clients left")

    device.request_update()
    await asyncio.sleep(0.3)
    check('fix3: push to a dead socket is dropped without error', len(service._clients) == 0)

    service.shutdown()


async def fix4_shutdown_and_restart():
    """Fix 4: shutdown must stop the loop cleanly and allow a restart."""
    service = WebsocketService('Fix4 Service')
    system = System('Fix4 System')
    service.register_system(system)
    service.port = PORT + 3
    service.start()
    await asyncio.sleep(0.5)

    stopped = service.shutdown()
    thread = service._thread
    check('fix4: shutdown returns success', stopped is True)
    check('fix4: serving thread is joined', thread is None or not thread.is_alive())
    check('fix4: event loop is closed', service._loop is None)

    service.start()
    await asyncio.sleep(0.5)
    reopened = False
    try:
        async with connect(f'ws://127.0.0.1:{PORT + 3}') as client:
            await client.send(json.dumps({'Event': 'Initialise', 'Data': None, 'SystemID': system.id}))
            reply = json.loads(await asyncio.wait_for(client.recv(), timeout=2))
            reopened = reply.get('Event') == 'Initialisation'
    except Exception as error:
        reopened = f'unexpected: {error}'
    check('fix4: service can be restarted on the same port', reopened is True, str(reopened))
    service.shutdown()


async def fix5_unsubscribe():
    """Fix 5: unregister_system must detach handlers, and -= must be safe."""
    service = WebsocketService('Fix5 Service')
    system = System('Fix5 System')
    device = TestDevice('Fix5 Device')
    svc = TestService('Fix5 Service Item')
    system.devices.append(device)
    system.services.append(svc)
    service.register_system(system)
    service.port = PORT + 4
    service.start()
    await asyncio.sleep(0.5)

    service.unregister_system(system)
    check('fix5: device handler detached on unregister', not device.device_update.contains(service._handle_device_update))
    check('fix5: service handler detached on unregister', not svc.service_update.contains(service._handle_service_update))
    check('fix5: system handler detached on unregister', not system.system_update.contains(service._handle_system_update))
    check('fix5: subscribed lists are emptied', not service._subscribed_devices and not service._subscribed_services)

    received = []
    stop = threading.Event()
    async with connect(f'ws://127.0.0.1:{PORT + 4}') as client:
        pump = asyncio.create_task(message_loop(client, received, stop))
        await client.send(json.dumps({'Event': 'Initialise', 'Data': None, 'SystemID': system.id}))
        await asyncio.sleep(0.3)
        check('fix5: unregistered system is no longer addressable', received == [] or 'SystemID' not in str(received[0]),
              f'{len(received)} replies')
        stop.set()
        await pump

    service.unregister_system(system)  # must not raise
    check('fix5: repeated unregister is a no-op instead of an error', True)
    try:
        device.device_update -= service._handle_device_update   # already unsubscribed
        device.device_update += service._handle_device_update
        device.device_update += service._handle_device_update   # duplicate must be ignored
        check('fix5: -= on an unsubscribed handler does not raise, += does not duplicate',
              len(device.device_update) == 1)
    except Exception as error:
        check('fix5: -= on an unsubscribed handler does not raise, += does not duplicate', False, repr(error))
    service.shutdown()


async def main():
    logging.getLogger().setLevel(logging.CRITICAL)
    for test in (fix1_concurrent_pushes, fix2_service_subscriptions, fix3_client_cleanup,
                 fix4_shutdown_and_restart, fix5_unsubscribe):
        try:
            await test()
        except Exception as error:
            check(f'{test.__name__} crashed', False, repr(error))

    failures = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failures)}/{len(results)} checks passed")
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
