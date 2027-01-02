"""Which ticket provider an installation uses: one of ACE-X's own (`local`, `fuji`) or one a package registers under
the entry point group `acex.ticket_providers`, chosen by ACEX_TICKETS_PROVIDER."""

import logging
from importlib.metadata import entry_points

from acex.settings.section import Section
from acex.tickets.fuji import FujiTicketProvider
from acex.tickets.local import LocalTicketProvider
from acex_devkit.tickets import TICKET_PROVIDER_GROUP, TicketProvider
from pydantic import BaseModel, create_model

logger = logging.getLogger("acex.tickets")


class UnknownTicketProvider(ValueError):
    pass


class TicketProviders:
    """The providers that can be chosen, and the one that is, made with its settings."""

    BUILT_IN: tuple[type[TicketProvider], ...] = (LocalTicketProvider, FujiTicketProvider)

    def __init__(self, db):
        self.db = db

    def available(self) -> dict[str, type[TicketProvider]]:
        found = {provider.name: provider for provider in self.BUILT_IN}
        for entry_point in entry_points(group=TICKET_PROVIDER_GROUP):
            if entry_point.name in found:
                logger.warning(
                    f"[tickets] the provider {entry_point.name!r} of a package is one of ACE-X's own: ignored"
                )
                continue
            try:
                found[entry_point.name] = entry_point.load()
            except Exception as exc:
                logger.warning(f"[tickets] the provider {entry_point.name!r} could not be loaded: {exc}")
        return found

    def make(self, name: str) -> TicketProvider:
        """The provider `name`, with its settings read from ACEX_TICKETS_<NAME>_<FIELD>."""
        providers = self.available()
        if name not in providers:
            raise UnknownTicketProvider(
                f"ACEX_TICKETS_PROVIDER is {name!r}, but there is no such ticket provider. There are: "
                f"{', '.join(sorted(providers))}."
            )
        provider = providers[name]
        settings = self.settings(provider)
        if provider is LocalTicketProvider:
            return LocalTicketProvider(self.db, settings)
        return provider(settings)

    @staticmethod
    def settings(provider: type[TicketProvider]) -> BaseModel | None:
        """The provider's settings, read as a section of its own (ACEX_TICKETS_<NAME>_<FIELD>) and given to it as
        its own model."""
        model = provider.settings_model
        if model is None:
            return None
        fields = {name: (field.annotation, field) for name, field in model.model_fields.items()}
        section = create_model(
            f"{model.__name__}Section", __base__=Section, __cls_kwargs__={"name": f"tickets.{provider.name}"}, **fields
        )
        return model.model_validate(section().model_dump())


__all__ = ["TicketProviders", "UnknownTicketProvider"]
