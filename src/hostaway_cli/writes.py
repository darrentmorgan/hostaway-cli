"""What a write is about to change, and how that is shown to an operator.

Every mutating command builds a list of :class:`Change` before it sends anything.
The list is the diff the operator reads, and it is also what the gate judges: a
command is protected because of the fields in front of it, never because of its
name (docs/adr/0001).  Nothing here does I/O or knows about Hostaway's HTTP.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from hostaway_cli._ids import is_id_field, same_id

# A secret is never printed, on a dry run no more than on an applied write: a diff
# scrolls into terminal history and screen shares.
REDACTED = "***"

UNSET = "(unset)"

# The four caption fields Hostaway exposes on a photo. One caption fills all of them:
# the channels have no reason to carry different words for the same picture.
CAPTION_FIELDS = ("caption", "airbnbCaption", "vrboCaption", "bookingEngineCaption")

# A deletion has no wire key of its own — the change is a row's absence — so it is
# named here and then reads like any other protected field in a diff or a refusal.
DELETES_LISTING = "delete:listing"
DELETES_IMAGE = "delete:image"

# The fields whose change moves money or bookings, and what a refusal calls each
# one (docs/adr/0001). This is the whole set, in one place, and the gate is asked
# about the change rather than the command: a calendar write carrying only a
# minimum stay is ordinary, the same write carrying availability is not. Channel
# markups, stays, closures and notes are ordinary writes and are absent by design.
PROTECTED_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        "price": "price",
        "currencyCode": "currency",
        "cleaningFee": "cleaning fee",
        "refundableDamageDeposit": "damage deposit",
        "pmCommission": "commission/payout formula",
        "isAvailable": "calendar availability",
        DELETES_LISTING: "deletion of a listing",
        DELETES_IMAGE: "deletion of a listing photo",
    }
)


@dataclass(frozen=True)
class Change:
    """One field a write is about to change.

    ``field`` is the wire key Hostaway carries the value under, because that is
    what the gate and the read-back both match on. ``label`` is what the operator
    is shown when the wire key is not the word they used. ``typed`` is the text a number
    was typed as, when nothing said whether it is one: ``1001`` may be a villa's name.
    """

    field: str
    before: Any
    after: Any
    label: str | None = None
    secret: bool = False
    typed: str | None = None

    @property
    def name(self) -> str:
        """What this change is called in a diff, a refusal or a read-back."""
        return self.label or self.field


def protected_fields_in(changes: Sequence[Change]) -> list[str]:
    """The protected fields this change actually touches, named as ADR 0001 names them."""
    names: list[str] = []
    for change in changes:
        label = PROTECTED_FIELDS.get(change.field)
        if label is not None and label not in names:
            names.append(label)
    return names


def diff_rows(changes: Sequence[Change]) -> list[dict[str, Any]]:
    """The before-and-after diff, one row per field, as the command prints it."""
    return [
        {
            "field": change.name,
            "before": _shown(change, change.before),
            "after": _shown(change, change.after),
        }
        for change in changes
    ]


def _shown(change: Change, value: Any) -> Any:
    """One side of one diff row, with a secret reduced to whether it is set."""
    if change.secret:
        return REDACTED if value not in (None, "") else UNSET
    return value


class _Marker:
    """What stands where a value is missing. It is equal to nothing a listing can carry."""


# What a read-back observed when it does not show the thing that was written: the day is
# missing, or the value is nothing the field can hold. It is no evidence either way, so
# it is neither a stored value nor a dropped one.
UNREAD = _Marker()

# One field of a write beside the value the listing carries when it is read back, or
# :data:`UNREAD` when the read-back does not show it.
Observation = tuple[Change, Any]

STORED = "stored"
DROPPED = "dropped"
UNVERIFIED = "unverified"


def readback_rows(observations: Sequence[Observation]) -> list[dict[str, str]]:
    """The read-back, one row per field: stored, dropped by Hostaway, or unverified.

    A field written across a range or across a set of rows is observed once per row
    and reported once: it is stored only if every row shows it stored. One row that
    shows another value is proof it was dropped, whatever the unread rows would say.
    """
    lost, unread = dropped(observations), unverified(observations)
    names = dict.fromkeys(change.name for change, _ in observations)
    return [
        {
            "field": name,
            "result": DROPPED if name in lost else UNVERIFIED if name in unread else STORED,
        }
        for name in names
    ]


def dropped(observations: Sequence[Observation]) -> list[str]:
    """The names of the fields the read-back shows under another value, in the order sent.

    Hostaway can accept a write, answer success and discard a field, so an applied
    write is not finished until the listing itself says so (docs/adr/0001).
    """
    names: list[str] = []
    for change, observed in observations:
        if observed is UNREAD or landed(change, observed) or change.name in names:
            continue
        names.append(change.name)
    return names


def unverified(observations: Sequence[Observation]) -> list[str]:
    """The names of the fields nothing is proved about, in the order sent."""
    lost = dropped(observations)
    unread = dict.fromkeys(change.name for change, observed in observations if observed is UNREAD)
    return [name for name in unread if name not in lost]


def landed(change: Change, observed: Any) -> bool:
    """Whether a read-back value is the one the write sent.

    One number or one piece of text is also itself when it comes back spelled the same
    under the other type, as it was sent or as it was typed: ``1001`` stored as ``"1001"``
    was not thrown away. Text sent empty is stored when it comes back null. A protected
    field gets no such allowance, because money that changes type is worth a look.
    """
    if same_value(observed, change.after, field=change.field):
        return True
    if change.field in PROTECTED_FIELDS:
        return False
    if observed is None:
        return bool(change.after == "")
    if not (_scalar(observed) and _scalar(change.after)):
        return False
    spellings = {str(change.after), change.typed}
    if isinstance(change.after, float) and change.after.is_integer():
        spellings.add(str(int(change.after)))
    return str(observed) in spellings


def _scalar(value: Any) -> bool:
    """One number or one piece of text. A bool is an int in Python and neither of these."""
    return isinstance(value, int | float | str) and not isinstance(value, bool)


def same_value(observed: Any, sent: Any, *, field: str = "") -> bool:
    """Compare a stored value with a sent one, ignoring what a write never controls.

    Hostaway hands every row of a sub-resource array an ``id`` of its own that a
    write does not send, answers a number in whatever width it likes and an ID as a
    number or as text, so a literal comparison would report a field dropped on every
    successful write. ``field`` is the wire key the value is under: only an ID may
    change type.
    """
    if isinstance(observed, list) and isinstance(sent, list):
        return _equal(_without_row_ids(observed), _without_row_ids(sent), field)
    return _equal(observed, sent, field)


def _equal(observed: Any, sent: Any, field: str) -> bool:
    """Equality all the way down, with an ID equal to itself under either type."""
    if isinstance(observed, dict) and isinstance(sent, dict):
        return observed.keys() == sent.keys() and all(
            _equal(observed[key], value, str(key)) for key, value in sent.items()
        )
    if isinstance(observed, list) and isinstance(sent, list):
        return len(observed) == len(sent) and all(
            _equal(row, sent_row, field) for row, sent_row in zip(observed, sent, strict=True)
        )
    # Plain ``==`` is exact between a whole number and a float; going through
    # ``float()`` would make neighbouring numbers above 2**53 equal.
    return same_id(observed, sent) if is_id_field(field) else bool(observed == sent)


def _without_row_ids(rows: Sequence[Any]) -> list[Any]:
    return [
        {key: value for key, value in row.items() if key != "id"} if isinstance(row, dict) else row
        for row in rows
    ]


def listing_observations(
    changes: Sequence[Change], listing: Mapping[str, Any]
) -> list[Observation]:
    """A missing field is not the same evidence as one returned with a null value."""
    return [
        (change, _as_read(change.after, listing.get(change.field, UNREAD))) for change in changes
    ]


def _as_read(sent: Any, observed: Any) -> Any:
    """A field as a read-back shows it, or ``UNREAD`` when what is there shows nothing.

    A name cannot be a list and an amenity set cannot be a word, so an answer of the wrong
    shape is no evidence. Nor are rows that lack the keys sent, in any order or number,
    unless one of them shows a value that no row sent has.
    """
    if isinstance(sent, list) != isinstance(observed, list) or (
        isinstance(observed, Mapping) and not isinstance(sent, Mapping)
    ):
        return UNREAD
    if isinstance(sent, list) and isinstance(observed, list):
        if len(sent) == len(observed) and _same_rows(sent, observed):
            return sent
        if _rows_show_too_little(sent, observed):
            return UNREAD
    return as_sent(sent, observed)


def _rows_show_too_little(sent: Sequence[Any], observed: Sequence[Any]) -> bool:
    """Do these rows agree with the ones sent as far as they go, and not go far enough?"""
    if not all(isinstance(row, Mapping) for row in sent):
        return False
    lacking = False
    for row in (row if isinstance(row, Mapping) else {} for row in observed):
        alike = [
            sent_row
            for sent_row in sent
            if all(
                same_value(row[key], value, field=key)
                for key, value in sent_row.items()
                if key in row
            )
        ]
        if not alike:
            return False
        lacking = lacking or any(not row.keys() >= sent_row.keys() for sent_row in alike)
    return lacking


def _same_rows(sent: Sequence[Any], observed: Sequence[Any]) -> bool:
    """Do two arrays of one length hold the same rows, whatever order they are in?

    An amenity set has no order, and Hostaway need not hand one back in the order sent.
    A row that lacks a key that was sent is not the same row, even when the value was null.
    """
    left = list(observed)
    for sent_row in sent:
        for index, row in enumerate(left):
            if (
                isinstance(row, Mapping)
                and isinstance(sent_row, Mapping)
                and not row.keys() >= sent_row.keys()
            ):
                continue
            if same_value(as_sent([sent_row], [row]), [sent_row]):
                del left[index]
                break
        else:
            return False
    return True


def as_sent(sent: Any, observed: Any) -> Any:
    """A read-back row projected onto the keys the write actually sent.

    Hostaway gives every row of a sub-resource array an ID of its own and a
    back-reference to the listing, neither of which a create sends, so comparing
    whole rows would report a field dropped on a write that landed perfectly.
    """
    if not isinstance(sent, list) or not isinstance(observed, list) or len(sent) != len(observed):
        return observed
    return [
        {key: row.get(key) for key in sent_row}
        if isinstance(sent_row, Mapping) and isinstance(row, Mapping)
        else row
        for sent_row, row in zip(sent, observed, strict=True)
    ]


def calendar_observations(
    changes: Sequence[Change], days: Sequence[Mapping[str, Any]], asked: Sequence[str]
) -> tuple[list[Observation], int]:
    """Observe every date requested and count the distinct ones Hostaway showed.

    A repeated date cannot stand in for a missing night, but any row for it can
    show that the change was dropped.
    """
    shown = {day: [row for row in days if row.get("date") == day] for day in asked}
    observations = [
        (change, _day_value(row, change))
        for change in changes
        for rows in shown.values()
        for row in rows or [{}]
    ]
    return observations, sum(bool(rows) for rows in shown.values())


def _day_value(day: Mapping[str, Any], change: Change) -> Any:
    """What one calendar day shows for a field, or ``UNREAD`` when it shows nothing usable.

    A day carries its flags and stays as numbers and its note as text, null when there is
    no note. Anything else is a day ``hsctl calendar`` would call unreadable.
    """
    value = day.get(change.field, UNREAD)
    readable = str | None if isinstance(change.after, str) else int | float
    return value if isinstance(value, readable) else UNREAD


def caption_observations(
    planned: Sequence[tuple[Change, int]], photos: Mapping[int, Mapping[str, Any]]
) -> list[Observation]:
    """An absent photo proves a deletion only if every photo kept is still shown."""
    kept = {image_id for change, image_id in planned if change.field != DELETES_IMAGE}
    absent = None if photos.keys() >= kept else UNREAD
    return [
        (
            change,
            absent
            if image_id not in photos and image_id not in kept
            else _captions_read(photos.get(image_id, {}), change.after),
        )
        for change, image_id in planned
    ]


def captions_of(image: Mapping[str, Any]) -> dict[str, Any]:
    """The four captions one photo carries, which is what a caption write controls."""
    return {field: image.get(field) for field in CAPTION_FIELDS}


def _captions_read(image: Mapping[str, Any], sent: Mapping[str, Any] | None) -> Any:
    """The captions a photo shows after a write, or ``UNREAD`` when it does not show them.

    With nothing sent the photo was to be deleted, and any photo still there says it was not.
    """
    if sent is None:
        return captions_of(image)
    # A caption is text, or null when there is none. Anything else shows nothing.
    shown = {key: image[key] for key in sent if key in image and isinstance(image[key], str | None)}
    differs = any(value != sent[key] for key, value in shown.items())
    return captions_of(image) if differs or len(shown) == len(sent) else UNREAD
