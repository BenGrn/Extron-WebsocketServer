"""Unit tests for the HTTP side of WebsocketService (_process_request).

/Systems is the one non-websocket endpoint the server answers, and it is the
endpoint that decides what an unauthenticated GET can see.

Run from the repository root:  python3 tests/test_http_endpoints.py
"""

import json
import os
import sys
from http import HTTPStatus

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from modules.devices import DeviceA                          # noqa: E402
from modules.evokeav.core import System                  # noqa: E402
from modules.services.websocketservice import WebsocketService  # noqa: E402


class FakeRequest:
    def __init__(self, path, headers=None):
        self.path = path
        self.headers = headers if headers is not None else {}


class FakeConnection:
    def __init__(self):
        self.id = 'http-1'
        self.responded = None

    def respond(self, status, body):
        self.responded = (status, body)
        return self.responded


def service_with_system():
    service = WebsocketService('Test Service')
    service.port = 50598
    system = System('Room')
    system.devices.append(DeviceA('Projector'))
    service._systems.append(system)
    return service, system


async def test_upgrade_request_is_left_to_the_websocket_handshake():
    service, _ = service_with_system()
    connection = FakeConnection()
    result = await service._process_request(connection, FakeRequest('/', {'Connection': 'Upgrade'}))
    assert result is None, 'a websocket upgrade must return None so serve() completes the handshake'
    assert connection.responded is None, 'the handshake was answered as an HTTP request'


async def test_get_systems_returns_the_registered_systems_as_json():
    service, system = service_with_system()
    connection = FakeConnection()
    await service._process_request(connection, FakeRequest('/Systems'))
    assert connection.responded is not None, 'no response was produced'
    status, body = connection.responded
    assert status == HTTPStatus.OK, f'status was {status}'
    parsed = json.loads(body)
    assert parsed[0]['Name'] == 'Room' and parsed[0]['Id'] == system.id
    assert parsed[0]['Devices'][0]['Type'] == 'DeviceA'
    assert 'SystemUpdate' not in parsed[0], 'the event object leaked into the response'


async def test_unknown_path_is_rejected():
    service, _ = service_with_system()
    connection = FakeConnection()
    await service._process_request(connection, FakeRequest('/Secret'))
    status, body = connection.responded
    assert status == HTTPStatus.NOT_FOUND, f'status was {status}'
    assert 'not found' in body.lower()


async def test_systems_response_is_valid_when_no_systems_are_registered():
    service = WebsocketService('Test Service')
    service.port = 50598
    connection = FakeConnection()
    await service._process_request(connection, FakeRequest('/Systems'))
    status, body = connection.responded
    assert status == HTTPStatus.OK and json.loads(body) == []


async def test_response_is_json_even_though_it_is_sent_as_text():
    """A client parsing the body must not have to cope with Python repr syntax."""
    service, _ = service_with_system()
    connection = FakeConnection()
    await service._process_request(connection, FakeRequest('/Systems'))
    body = connection.responded[1]
    assert "'Id':" not in body, 'the response looks like a Python repr, not JSON'


if __name__ == '__main__':
    import harness
    sys.exit(harness.main(__file__))
