"""Unit tests for WebsocketService message handling and client bookkeeping.

These exercise the service in isolation - no sockets, no threads from the server -
so a failure points at the service, not at the network.

Run from the repository root:  python3 tests/test_service_messages.py
"""

import asyncio
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from modules.devices import DeviceA                                    # noqa: E402
from modules.evokeav.core import System                            # noqa: E402
from modules.services.websocketservice import (                        # noqa: E402
    ComplexEncoder, WebsocketClient, WebsocketMessage, WebsocketMessageEncoder, WebsocketService,
)

SYSTEM_ID = 'system-under-test'


class FakeConnection:
    """Stands in for ServerConnection: an id and an awaitable send()."""

    def __init__(self, connection_id='conn-1'):
        self.id = connection_id
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)


def make_service():
    service = WebsocketService('Test Service')
    service.port = 50599                      # never bound by these tests
    return service


# --- Message encoding --------------------------------------------------------

def test_unknown_keys_in_an_inbound_message_are_ignored():
    """A client sending extra fields must not raise TypeError in the handler."""
    message = WebsocketMessageEncoder.deserialize_websocket_message(
        {'Event': 'Command', 'Data': {'power': 'on'}, 'SystemID': SYSTEM_ID, 'Sequence': 42, 'Junk': [1, 2]})
    assert isinstance(message, WebsocketMessage), f'got {type(message).__name__}'
    assert (message.Event, message.SystemID) == ('Command', SYSTEM_ID)
    assert message.Data == {'power': 'on'}
    assert not hasattr(message, 'Sequence') and not hasattr(message, 'Junk'), 'unknown keys were accepted'


def test_payload_without_a_system_id_is_left_alone():
    payload = {'Event': 'Discovery'}
    assert WebsocketMessageEncoder.deserialize_websocket_message(payload) is payload


def test_outbound_message_serialises_the_bound_system():
    service = make_service()
    system = System('Room')
    system.devices.append(DeviceA('Projector'))
    payload = json.dumps(
        WebsocketMessage('Initialisation', system, system.id), cls=ComplexEncoder)
    parsed = json.loads(payload)
    assert parsed['Event'] == 'Initialisation'
    assert parsed['Data']['Name'] == 'Room'
    assert parsed['Data']['Devices'][0]['Type'] == 'DeviceA'
    assert 'DeviceUpdate' not in parsed['Data']['Devices'][0]


def test_unserialisable_payload_is_logged_not_raised():
    """A device that cannot be serialised must not take the connection handler down."""
    service = make_service()

    class Broken:
        def reprJSON(self):
            raise TypeError('nope')

    connection = FakeConnection()
    client = WebsocketClient(connection, SYSTEM_ID)
    asyncio.run(service._send_event(client, WebsocketMessage('DeviceUpdate', Broken(), SYSTEM_ID)))
    assert connection.sent == [], 'an unserialisable message was sent anyway'


# --- Client bookkeeping ------------------------------------------------------

def test_clients_are_filtered_without_mutating_the_list():
    service = make_service()
    keep = WebsocketClient(FakeConnection('keep'), SYSTEM_ID)
    drop = WebsocketClient(FakeConnection('drop'), 'other-system')
    service._clients = [keep, drop]

    snapshot = service._clients_for(lambda client: client.system_id == SYSTEM_ID)
    assert snapshot == [keep], 'the predicate filter did not select the right clients'
    assert service._clients == [keep, drop], 'the live list was mutated by a read'

    service._remove_clients_for_connection(keep.server_connection)
    assert service._clients == [drop], 'closing a connection did not remove its client'


def test_dispatch_is_ignored_when_the_server_is_not_running():
    service = make_service()
    service._loop = None
    connection = FakeConnection()
    service._dispatch(WebsocketClient(connection, SYSTEM_ID), WebsocketMessage('DeviceUpdate', DeviceA('Projector'), SYSTEM_ID))
    assert service._pending == set() and connection.sent == [], 'a send was queued with no running loop'


def test_dispatch_schedules_the_send_on_the_serving_loop():
    """The behaviour that the first fix was about: sends belong to the serving loop."""
    service = make_service()
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True, name='test-serving-loop')
    thread.start()
    service._loop = loop
    try:
        connection = FakeConnection()
        client = WebsocketClient(connection, SYSTEM_ID)
        device = DeviceA('Projector')

        for _ in range(5):
            service._dispatch(client, WebsocketMessage('DeviceUpdate', device, SYSTEM_ID))

        deadline = time.time() + 3.0
        while time.time() < deadline and len(connection.sent) < 5:
            time.sleep(0.01)

        assert len(connection.sent) == 5, f'{len(connection.sent)} of 5 sends reached the connection'
        for payload in connection.sent:
            assert json.loads(payload)['Event'] == 'DeviceUpdate'
        deadline = time.time() + 3.0
        while time.time() < deadline and service._pending:
            time.sleep(0.01)
        assert service._pending == set(), 'completed sends were not cleared from the pending set'
    finally:
        service._loop = None
        loop.call_soon_threadsafe(loop.stop)
        thread.join(3.0)
        loop.close()


if __name__ == '__main__':
    import harness
    sys.exit(harness.main(__file__))
