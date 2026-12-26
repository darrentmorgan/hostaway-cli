# Changelog

Notable changes to `hostaway-cli`, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the versions follow
[semantic versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- `export` and `--export` now report `export_failed` when Hostaway answers HTTP 200 with
  `{"status": "fail"}`. If an earlier attempt may have queued the export, they report
  `sent_unverified`. A verified write still counts as applied.
- An unverified door code or wifi password write now points to Hostaway so the check
  does not print the secret. An unverified `create` warns that a second run could make
  a duplicate listing.
- `dropped` says what the read-back showed without claiming Hostaway reported success.
- When `amenities-set` cannot read the amenities, it suggests checking just that field
  or the listing summary if the field is missing. Neither check prints door codes or
  wifi passwords.
- Listing drafts show Yes or No in house rules and keep instant booking off for
  `instant_bookable: "no"`, `"false"` or `"off"`. Invalid settings now stop the command.
- IDs that Hostaway sends as text (`"1001"`) are read as the same ID as the number. Hostaway
  is changing the JSON type of its identifiers one endpoint at a time from 23 November 2026,
  with the values unchanged. Both forms now match in catalogs, listing pages, amenity sets,
  photo captions, new listings, reservation paging and the read-back after a write. IDs above
  2^53 are compared exactly.
- `amenities-set` no longer treats an amenity it cannot read as absent. Hostaway replaces the
  whole set on every write, so an `--apply` that met amenity IDs as text would have deleted
  them. A row with no readable amenity ID now stops the command with nothing sent.
- `reservations-created` pages past the first page when reservation IDs arrive as text.
- `calendar-set --apply` says `applied` only when the read-back shows the change on every day
  of the range. A read-back with no days, or only some of them, used to pass.
- No write is called `applied` or `dropped` on a read-back that does not show it. An empty,
  partial or unreadable read-back now ends in `Sent, not verified`, code `sent_unverified`,
  exit `1`, with the field marked `unverified`. `captions` no longer takes a photo set it
  cannot read as proof that photos were deleted, and `create` and `backfill` no longer call rows
  dropped because they came back in another order.
- An update whose own answer cannot be read is now read back instead of ending in `protocol`.
  One that times out or meets a failure on Hostaway's side, on any of its attempts, ends in `sent_unverified`, not
  `unreachable` or `hostaway_down`: it may have landed, and the old hint said to send it again.
- A field missing from the read-back is `unverified`, not `dropped`: `dropped` now always means
  the read-back shows another value. Array rows that come back without some of their keys are
  `unverified` in any order or number.
- An export that times out, meets a failure on Hostaway's side or gets an unreadable answer ends
  in `sent_unverified`. It said nothing reached the channel and to run it again.
- When the read-back fails, the hint names the command that shows the fields just written.
- `listings`, `calendar` and `reservation-lookup` stop with code `protocol` when Hostaway's
  answer is not a list of rows. They said 0 and exited `0`. `get` and `listing-amenities` do
  the same for a listing or an amenity set they cannot read.
- `--start`, `--end`, `--departure-start` and `--departure-end` take `YYYY-MM-DD` only. Other
  ISO forms such as `20270201` and `2027-W05-3` were sent to Hostaway as typed.
- `reservation-lookup` lists and counts a reservation once when Hostaway returns it twice.
- NaN and infinities are refused before the diff, in `set` options, `--field` and drafts. They
  ended in a Python error.
- `set --field` sends a value as text when the listing holds text there, and no longer calls
  `externalListingName=1001` dropped when it comes back as `"1001"`. Outside protected fields,
  a number stored as the same text, or text as the same number, counts as stored, and so does
  text that was cleared and comes back null.

### Changed

- The `totals` of `reservation-lookup` have a new `stays` column. Cancelled reservations are on
  a line of their own, so the `not cancelled` line no longer includes them. Before this, one
  line per currency held both.
- Python API: `list_listings`, `get_listing_availability`, `search_bookings` and `get_reviews`
  raise `HostawayProtocolError` for an answer that is not a list of rows. They returned an empty
  list.
- An ID is never altered to make it fit. `captions` refuses a plan whose photo ID is not a
  whole number (`501.7` was read as `501`), and `amenities-set --add 07` no longer means `7`.
- Python API: `get_amenities` and the other catalog reads still return `id` as an `int`, and
  `HostawayListingPage.listing_ids` still holds `int`. Bodies handed back as Hostaway sent
  them, such as `get_listing` and `create_listing`, carry IDs in whichever form arrived.
  `update_listing_amenities` now raises `ValueError` for an ID that is not a positive whole
  number.

## [0.1.1] - 2026-12-10

### Fixed

- `hsctl <command> --help` no longer crashes with `AttributeError` on a fresh install that
  resolves typer 0.29. typer is now limited to the tested range, `>=0.27.2,<0.30`.
- The package ships `py.typed`, so type checkers read its types in projects that import
  `hostaway_cli`.

## [0.1.0] - 2026-12-09

### Added

- `hsctl`, a terminal client for one Hostaway account: `doctor`, `listings`, `get`,
  `calendar`, `amenities`, `listing-amenities`, `reservation-lookup`, `set`, `create`,
  `backfill`, `captions`, `calendar-set`, `amenities-set`, `export` and `version`.
- Agent-first CLI output: every command answers on stdout as one TOON document with
  `notices[N]:` and `help[N]:` lines naming the next command to run, while the surface
  banner stays on stderr (`docs/adr/0005`).
- Bare `hsctl` home view showing the surface, account, setup state and commands without
  calling Hostaway, `-v` / `-V` / `--version` printing the bare version, and TOON
  `--help` output with flag types, defaults and examples.
- `skills/hsctl/SKILL.md` agent skill documenting `hsctl` conventions, write gates and
  exit codes.
- `HostawaySession`, a public async client for the same account, with typed errors, a
  transport that owns authentication, retry and rate limiting, and reads for listings,
  reservations, catalogs, reviews, finances and images.
- The write gate: every mutating command prints a diff and sends nothing until `--apply`,
  and a change touching a protected field needs `--allow-protected` as well
  (`docs/adr/0001`).
- A read-back after every applied write, naming any field Hostaway accepted and did not
  store (`sent_unverified` on failure).
- The surface banner: every command says which account it is on and whether the surface is
  LIVE or SANDBOX, judged from the base URL alone (`docs/adr/0004`).
- Credentials from the environment only, and an optional owner-only token cache that
  refuses to load for a different account (`docs/adr/0003`).
- House defaults, fill-only-if-empty fields and channel markups as operator configuration,
  with an example file shipped and no built-in values (`docs/adr/0002`).
- `reservation-lookup` prints a fixed allowlist of reservation fields with per-currency
  totals; guest name, email and phone are never in it.
- A local fake Hostaway server, tapes and narration under `scripts/demo/`, so the tool can
  be tried with invented data and no account.
- An offline test suite, a scrub test that fails on any denylisted real-account string, and
  CI running lint, format, types and tests on Python 3.11 and 3.13.

### Changed

- **Breaking:** stdout changed from plain text and JSON to TOON documents, and errors and
  usage mistakes (including unknown flags, with valid flags listed) now print on stdout
  with a structured `code:` instead of Rich boxes on stderr.
- `get` shows key fields by default and accepts `--fields`, `--full` and `--json`;
  `listings` accepts `--fields` and `--offset` with next-page hints;
  `reservation-lookup` restricts `--fields` to safe fields.
