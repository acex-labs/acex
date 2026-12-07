from sqlalchemy import String, cast, func, or_, select

# A Postgres integer holds at most ten digits and the largest nine-digit number always fits. A longer
# number is not an id, and comparing it to an id column would be refused by the database.
MAX_ID_DIGITS = 9


def id_match(text: str, id_column):
    """The condition that a row has the id the text spells, or None when the text is not a number."""
    if text.isascii() and text.isdigit() and len(text) <= MAX_ID_DIGITS:
        return id_column == int(text)
    return None


def quick_match(text: str, columns, id_column=None):
    """The condition a list's ``q`` puts on its rows: any of the columns contains the text.

    Matching ignores case. A typed ``%`` or ``_`` is that character, not a wildcard (autoescape).
    Each column is cast to text, so an enum column (an asset's vendor) or a number matches on
    every database, SQLite included.

    With ``id_column``, a text made only of digits also matches the row with that id, so the number
    shown as an ID in a list can be typed into the same box.
    """
    conditions = [cast(column, String).icontains(text, autoescape=True) for column in columns]
    by_id = id_match(text, id_column) if id_column is not None else None
    if by_id is not None:
        conditions.append(by_id)
    return or_(*conditions)


def as_list(value) -> list:
    """The values a filter was given: none, one, or several. A blank value is no value, as it was for a single one.

    A list filter arrives from the API as a list. Code that calls a service directly may still pass the one value
    the filter took before it accepted several, and that keeps working.
    """
    values = list(value) if isinstance(value, (list, tuple, set)) else [value]
    return [v for v in values if v is not None and v != ""]


def exact_any(column, values):
    """The condition that the column holds any of the values, as a whole value and ignoring case.

    This is the filter for a name picked from a list of names: `hq` is not also `hq-2`, which a contains match
    would make it. Both sides are lowered by the database, so the same text matches on every database, whatever
    it does with non-ASCII letters. The column is cast to text, so an enum column (an asset's vendor) works too.
    """
    return func.lower(cast(column, String)).in_([func.lower(str(value)) for value in values])


def distinct_values(adapter, columns: dict) -> dict[str, list[str]]:
    """The values each column holds, for a list's filters to offer: each value once, blanks left out.

    `columns` maps the name to give a set of values to the column to read them from. Values that differ only in case
    are one value, as the filters see them, and the first spelling in the sorted order is the one offered. Nothing is
    offered when the adapter has no database to ask.
    """
    db = getattr(getattr(adapter, "plugin", None), "db", None)
    if db is None:
        return {name: [] for name in columns}
    session = next(db.get_session())
    try:
        found = {name: session.scalars(select(column).distinct()).all() for name, column in columns.items()}
    finally:
        session.close()

    def values(raw) -> list[str]:
        offered: dict[str, str] = {}
        for value in sorted({str(v) for v in raw if v}, key=lambda v: (v.casefold(), v)):
            offered.setdefault(value.casefold(), value)
        return list(offered.values())

    return {name: values(raw) for name, raw in found.items()}
