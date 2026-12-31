"""Read-back evidence before the CLI reports a write (ADR 0001 and docs/architecture.md)."""

from __future__ import annotations

from hostaway_cli.writes import (
    CAPTION_FIELDS,
    DELETES_IMAGE,
    Change,
    as_sent,
    calendar_observations,
    caption_observations,
    listing_observations,
    readback_rows,
)
from hostaway_mocks import photo


def test_backfill_compares_only_the_columns_it_would_send() -> None:
    sent = [{"bedTypeId": 4, "quantity": 2, "bedroomNumber": 1}]
    current = [{"id": 9100, "listingId": 1001, "bedTypeId": 4, "quantity": 1, "bedroomNumber": 1}]

    assert as_sent(sent, current) == [{"bedTypeId": 4, "quantity": 1, "bedroomNumber": 1}]


def test_listing_rows_match_once_each_regardless_of_order_or_id_spelling() -> None:
    beds = [
        {"bedTypeId": 4, "quantity": 2, "bedroomNumber": 1},
        {"bedTypeId": 7, "quantity": 1, "bedroomNumber": 2},
    ]
    change = Change("listingBedTypes", None, beds)
    first = {**beds[0], "id": 9100, "bedTypeId": "4"}
    second = {**beds[1], "id": 9101, "bedTypeId": "7"}

    for rows, expected in [([second, first], "stored"), ([first, first], "dropped")]:
        observed = listing_observations([change], {"listingBedTypes": rows})
        assert readback_rows(observed) == [{"field": "listingBedTypes", "result": expected}]


def test_incomplete_rows_only_show_a_drop_when_they_contradict_the_write() -> None:
    beds = [{"bedTypeId": 4, "quantity": 2, "bedroomNumber": 1}]
    change = Change("listingBedTypes", None, beds)

    for quantity, expected in [(2, "unverified"), (1, "dropped")]:
        observed = listing_observations([change], {"listingBedTypes": [{"quantity": quantity}]})
        assert readback_rows(observed) == [{"field": "listingBedTypes", "result": expected}]


def test_a_missing_field_does_not_show_that_text_was_cleared() -> None:
    changes = [Change("description", "Garden", ""), Change("houseRules", "No pets", "")]

    observed = listing_observations(changes, {"description": None})

    assert readback_rows(observed) == [
        {"field": "description", "result": "stored"},
        {"field": "houseRules", "result": "unverified"},
    ]


def test_a_calendar_day_can_show_a_cleared_note_but_not_a_readable_stay() -> None:
    changes = [Change("note", "Owner stay", ""), Change("minimumStay", 2, 3)]
    days = [{"date": "2027-02-01", "note": None, "minimumStay": "3"}]

    observed, seen = calendar_observations(changes, days, ["2027-02-01"])

    assert seen == 1
    assert readback_rows(observed) == [
        {"field": "note", "result": "stored"},
        {"field": "minimumStay", "result": "unverified"},
    ]


def test_a_duplicate_day_can_show_a_drop_but_cannot_cover_another_day() -> None:
    changes = [Change("isAvailable", 1, 0), Change("minimumStay", 2, 3)]
    days = [
        {"date": "2027-02-01", "isAvailable": 0, "minimumStay": 3},
        {"date": "2027-02-01", "isAvailable": 1, "minimumStay": 3},
    ]

    observed, seen = calendar_observations(changes, days, ["2027-02-01", "2027-02-02"])

    assert seen == 1
    assert readback_rows(observed) == [
        {"field": "isAvailable", "result": "dropped"},
        {"field": "minimumStay", "result": "unverified"},
    ]


def test_an_old_channel_caption_is_evidence_even_if_other_captions_are_missing() -> None:
    sent = dict.fromkeys(CAPTION_FIELDS, "Pool at dusk")
    planned = [(Change("caption", None, sent), 501)]

    for text, expected in [("Pool", "dropped"), ("Pool at dusk", "unverified")]:
        observed = caption_observations(planned, {501: {"airbnbCaption": text}})
        assert readback_rows(observed) == [{"field": "caption", "result": expected}]


def test_a_missing_photo_only_proves_deletion_when_the_kept_photos_are_present() -> None:
    kept = Change("caption", None, dict.fromkeys(CAPTION_FIELDS, "Pool"), label="photo 1")
    deleted = Change(DELETES_IMAGE, dict.fromkeys(CAPTION_FIELDS, "Kitchen"), None, label="photo 2")
    planned = [(kept, 501), (deleted, 502)]

    for photos, expected in [({}, "unverified"), ({501: photo(501, 1, "Pool")}, "stored")]:
        observed = caption_observations(planned, photos)
        assert readback_rows(observed)[1] == {"field": "photo 2", "result": expected}
