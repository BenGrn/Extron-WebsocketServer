"""Unit tests for the EvokeAV core: Event, DeviceBase, ServiceBase and their serialisation.

Run from the repository root:  python3 tests/test_core.py
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from modules.evokeav.core import (          # noqa: E402
    DeviceBase, DeviceSerialization, ServiceBase, ServiceSerialization, System,
)
from modules.devices import DeviceA, DeviceB    # noqa: E402
from modules.evokeav.core.event import Event  # noqa: E402


class SampleService(ServiceBase):
    """A minimal ServiceBase used to exercise the service side of the core."""

    def __init__(self, name=None):
        self.state = 'idle'
        self._hidden = 'private'
        super().__init__(name)

    @property
    def running_state(self):
        return self.state


# --- Event -------------------------------------------------------------------

def test_event_subscribe_is_idempotent():
    event = Event()
    handler = lambda sender, args: None
    event += handler
    event += handler
    assert len(event) == 1, f'subscribing twice produced {len(event)} handlers'


def test_event_unsubscribe_is_tolerant():
    event = Event()
    handler = lambda sender, args: None
    other = lambda sender, args: None
    event += handler
    try:
        event -= other                      # never subscribed
    except Exception as error:
        raise AssertionError(f'unsubscribing an unknown handler raised {type(error).__name__}: {error}')
    assert len(event) == 1, f'unexpected subscription change: {len(event)}'
    event -= handler
    event -= handler                        # removing twice must not raise
    assert len(event) == 0, f'handler was not removed: {len(event)}'


def test_event_contains_and_membership():
    event = Event()
    handler = lambda sender, args: None
    assert handler not in event and not event.contains(handler)
    event += handler
    assert handler in event and event.contains(handler)
    event -= handler
    assert not event.contains(handler)


def test_event_invoke_passes_sender_and_args():
    event = Event()
    seen = []
    event += lambda sender, args: seen.append((sender, args))
    sender = object()
    args = object()
    event.invoke(sender, args)
    assert seen == [(sender, args)], f'handler received {seen}'
    assert event.value is args, 'Event.value did not report the last event emitted'


def test_event_invoke_iterates_a_snapshot():
    """A handler that unsubscribes itself must not disturb the current invoke."""
    event = Event()
    calls = []

    def self_removing(sender, args):
        nonlocal event
        calls.append('first')
        event -= self_removing

    event += self_removing
    event += lambda sender, args: calls.append('second')
    event.invoke(object(), object())
    assert calls == ['first', 'second'], f'invoke order was {calls}'
    assert len(event) == 1, f'only the self-removing handler should be gone, {len(event)} left'


# --- DeviceBase / ServiceBase ------------------------------------------------

def test_missing_name_reports_the_class():
    for cls in (DeviceA, DeviceB, SampleService):
        try:
            cls()
        except Exception as error:
            assert cls.__name__ in str(error), (
                f'{cls.__name__}() without a name raised {type(error).__name__}: {error} '
                f'- the class name must appear in the message')
        else:
            raise AssertionError(f'{cls.__name__}() without a name did not raise')


def test_identifiers_are_stable_for_a_name():
    a, b = DeviceA('Projector'), DeviceA('Projector')
    c = DeviceA('Screen')
    assert a.id == b.id, 'same name produced different ids'
    assert a.id != c.id, 'different names produced the same id'
    assert a.type == 'DeviceA' and a.name == 'Projector'


def test_repr_json_excludes_internals_and_includes_properties():
    payload = DeviceA('Projector').reprJSON()
    assert set(payload) == {'Id', 'Name', 'Type', 'PropA', 'Test'}, f'keys were {sorted(payload)}'
    assert 'DeviceUpdate' not in payload and 'JsonExcludedProperties' not in payload
    assert payload['Test'] == 'value', 'the property getter was not serialised'


def test_service_repr_json_excludes_its_event():
    payload = SampleService('Bridge').reprJSON()
    assert set(payload) == {'Id', 'Name', 'Type', 'State', 'RunningState'}, f'keys were {sorted(payload)}'
    assert payload['Type'] == 'SampleService'


def test_serialised_system_graph_is_json_serialisable():
    from modules.services.websocketservice import ComplexEncoder

    system = System('Room')
    system.devices.append(DeviceA('Projector'))
    system.services.append(SampleService('Bridge'))
    text = json.dumps(system, cls=ComplexEncoder)
    parsed = json.loads(text)
    assert parsed['Name'] == 'Room'
    assert parsed['Devices'][0]['PropA'] == 'Test'
    assert parsed['Services'][0]['RunningState'] == 'idle'
    assert 'SystemUpdate' not in parsed and 'DeviceUpdate' not in parsed['Devices'][0]


def test_update_property_validates_before_setting():
    device = DeviceA('Projector')
    received = []
    device.device_update += lambda sender, args: received.append(args.device.name)

    device.update_property('missing_property', 'x')      # not present
    assert not received, 'an unknown property must not trigger an update'
    device.update_property('prop_a', 7)                  # wrong type
    assert device.prop_a == 'Test', 'a type mismatch changed the value'
    device.update_property('prop_a', 'Test')             # same value: no update
    assert not received, 'setting an unchanged value must not trigger an update'

    device.update_property('prop_a', 'Changed')          # real change
    assert device.prop_a == 'Changed', 'the value was not set'
    assert received == ['Projector'], f'update subscribers were {received}'


def test_device_deserialisation_rebuilds_a_device():
    device = DeviceSerialization.deserialize_device({'Type': 'DeviceA', 'Name': 'Projector', 'PropA': 'Lamp'})
    assert isinstance(device, DeviceA), f'got {type(device).__name__}'
    assert device.prop_a == 'Lamp', 'PascalCase keys were not mapped back to snake_case'
    assert device.name == 'Projector'


def test_deserialisation_of_a_plain_dict_returns_the_dict():
    payload = {'Event': 'Initialisation', 'Data': {}}
    assert DeviceSerialization.deserialize_device(payload) is payload
    assert ServiceSerialization.deserialize_device(payload) is payload


if __name__ == '__main__':
    import harness
    sys.exit(harness.main(__file__))
