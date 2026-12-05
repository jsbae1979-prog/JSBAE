"""Internal context for a separately validated scheduled character operation."""
from contextvars import ContextVar

_ACTIVE = ContextVar('newsflow_scheduled_character_authority', default=None)


def automated_authority(job_id, action):
    """Return the run only inside an exact scheduler capability, never a UI claim."""
    value = _ACTIVE.get()
    if (action not in {'prepare', 'render'} or not isinstance(value, tuple) or len(value) != 3 or value[0] != action
            or value[1] != job_id):
        return None
    return value[2]


def automated_script_authority(job_id):
    return automated_authority(job_id, 'prepare')
