"""The acting user of a request, for the columns that say who created and who last changed an object."""

from acex.api import auth
from acex.models.authorship import ACTOR, CLIENT
from fastapi import Depends


async def bind_actor(user: dict = Depends(auth.get_current_user)) -> None:  # noqa: B008
    """Make the user of this request the one that `created_by` and `updated_by` name, and its client the one the audit
    log names, for the rest of the request.

    A request without a person (dev mode, the public ZTP routes) is `anonymous`.

    It has to be `async`. `get_current_user` is a plain `def`, which FastAPI runs in a thread, and a context variable
    that is set there is not seen by the endpoint. Set here, in the request's own task, it is seen by async endpoints
    and by sync ones (their thread starts from a copy of this context).
    """
    ACTOR.set(auth.actor_of(user))
    CLIENT.set(user.get("azp"))
