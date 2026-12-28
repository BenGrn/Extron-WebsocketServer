import threading
from typing import Callable

class Event:
    """An event class that mimics C# events.
    To create an event object my_event = Event().
    Default values may be passed to the event constructor if required.
    To subscribe provide a callback method to the event: my_event += callback.
    To remove subscription: my_event -= callback.
    Subscribing the same callback twice has no effect, and removing a callback
    that is not subscribed is ignored rather than raising.
    To raise an event call: my_event.invoke(sender, event_args).
    Callback function signature must match the arguments raised.
    Callbacks are not threaded and may block."""

    def __init__(self, default_event: object = None):
        self.subscriptions: list[Callable] = []
        self._last_event = default_event  
        self._lock = threading.Lock()
    
    def __iadd__(self, sub):
        with self._lock:
            if sub not in self.subscriptions:
                self.subscriptions.append(sub)
        return self
    
    def __isub__(self, sub):
        with self._lock:
            if sub in self.subscriptions:
                self.subscriptions.remove(sub)
        return self
    
    def contains(self, sub) -> bool:
        """True when sub is currently subscribed to this event."""
        with self._lock:
            return sub in self.subscriptions
    
    def invoke(self, sender: object, event: object):
        with self._lock:
            self._last_event = event
            subscribers = tuple(self.subscriptions)
        for sub in subscribers:
            sub(sender, event)
    
    def __len__(self):
        with self._lock:
            return len(self.subscriptions)
    
    def __contains__(self, sub) -> bool:
        return self.contains(sub)

    @property
    def value(self):
        """A property to return the last event emitted."""
        return self._last_event