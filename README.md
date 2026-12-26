# hostaway-cli

`hsctl` is a terminal and Python client for operating one Hostaway account safely.
Every write is a dry run until you pass `--apply`; protected fields need `--allow-protected` as well;
every applied write is read back and compared.

Status: public, v0.1.1 (rough edges, feedback welcome).
`CONTEXT.md` holds the vocabulary, `docs/adr/` the
decisions that shape it, and work is tracked in GitHub Issues.

## Install

There is no PyPI release yet, so `hsctl` installs from this repository with
[uv](https://docs.astral.sh/uv/):

```sh
uv tool install git+https://github.com/darrentmorgan/hostaway-cli
hsctl version
```

That puts `hsctl` on your PATH in an environment of its own — nothing is added to a project
you are working on. To try it once without installing anything:

```sh
uvx --from git+https://github.com/darrentmorgan/hostaway-cli hsctl --help
```

Add `@` and a tag to pin a release
(`git+https://github.com/darrentmorgan/hostaway-cli@v0.1.1`), and
`uv tool upgrade hostaway-cli` to move up. Python 3.11 or newer is required; uv fetches one
if you have not got it.

The examples below type `hsctl` as an installed command. From a clone, prefix them with
`uv run` — see `CONTRIBUTING.md`.

## Credentials

By default, `hsctl` reads your account ID and secret from the environment. A `.env` file
beside the project is read too; an exported variable always wins over the file. A caller may
instead select `--credentials-stdin` and supply credentials over a non-terminal pipe
(`docs/adr/0006`).

For stdin credentials, put `--credentials-stdin` before the command. Send one JSON object
with exactly `account_id` and `secret_key`, both nonempty strings, then close stdin. Never
put those values in command arguments, a shell command or a log. The input must not be a
terminal. A malformed document is refused without trying environment credentials. The surface
banner and write output redact the supplied account ID. `doctor` and the bare home view
continue to inspect only the environment; they do not accept this flag. The stdin path does
not load `.env`; set the nonsecret base URL and token-cache configuration in the process
environment if needed.

| Variable | | |
| --- | --- | --- |
| `HOSTAWAY_ACCOUNT_ID` | required by default | your numeric Hostaway account ID |
| `HOSTAWAY_SECRET_KEY` | required by default | that account's API secret |
| `HOSTAWAY_API_BASE_URL` | optional | defaults to `https://api.hostaway.com/v1` |
| `HSCTL_TOKEN_CACHE` | optional | path to the token cache file |
| `HSCTL_CONFIG` | optional | path to your configuration file; `create` and `backfill` refuse without it |
| `HSCTL_DOOR_CODE` | optional | the door code `hsctl set --door-code` writes |
| `HSCTL_WIFI_PASSWORD` | optional | the wifi password a `backfill` draft needs |

That is the whole list. The last two are secrets, so they are read from the environment
rather than taken on the command line, where a shell history would keep them.

```sh
export HOSTAWAY_ACCOUNT_ID=123456
export HOSTAWAY_SECRET_KEY=...
hsctl listings
hsctl get 100001
```

### The surface banner

Every command that talks to Hostaway prints one line to stderr before it sends anything:

```
hsctl LIVE | account 123456 | https://api.hostaway.com/v1
```

`LIVE` appears only when the base URL's host is `api.hostaway.com`; any other base URL — a
demo server, a stand-in, a proxy — is `SANDBOX`. The judgement is made from the URL alone,
never from a flag, because a flag can be set wrongly in either direction (`docs/adr/0004`).
The banner goes to stderr, so `hsctl get 100001 --json > listing.json` still gets clean JSON.

### The token cache

A Hostaway token is valid for years, so `HSCTL_TOKEN_CACHE` can point at a file where one
survives between commands:

```sh
export HSCTL_TOKEN_CACHE=~/.cache/hsctl/token.json
```

The file holds a live credential, so `hsctl` refuses to read it unless only its owner can
(mode `0600`), refuses it outright if it was written for a different account, and replaces
it atomically whenever it fetches a token. It is optional; without it every command
authenticates first. Give each account a file of its own.

## Configuration

House defaults, fill-only-if-empty fields and channel markups are yours, not the tool's.
`hsctl` reads them from a YAML file that `HSCTL_CONFIG` points at, and ships no built-in
values: a command that needs them and cannot find the file fails rather than applying
somebody else's house defaults (`docs/adr/0002`).

```sh
cp src/hostaway_cli/config.example.yaml ~/.config/hsctl/config.yaml
export HSCTL_CONFIG=~/.config/hsctl/config.yaml
```

The example documents every key. Its values are invented, so edit it against your own
account before you create or backfill a listing.

## Checking your setup

`hsctl doctor` looks at the whole setup at once and calls Hostaway not at all, so you can
find a missing secret or an unsafe token cache before a command that matters:

```
$ hsctl doctor
checks[4]{check,outcome,detail}:
  credentials,PASS,"account 123456, secret key set, both from the environment"
  surface,PASS,"LIVE | https://api.hostaway.com/v1"
  token cache,PASS,/home/you/.cache/hsctl/token.json is mode 0600 and holds a live token for account 123456
  configuration,WARN,"HSCTL_CONFIG is not set; reads are fine, but create and backfill will refuse without house defaults"
summary: "3 pass, 1 warn, 0 fail"
help[1]:
  Before create or backfill, point HSCTL_CONFIG at your configuration file (src/hostaway_cli/config.example.yaml documents every key)
```

Every check reports, whatever the ones before it found. `FAIL` means something is wrong and
`doctor` exits `2`; `WARN` means something optional is absent — no token cache, no
configuration — and does not. The whole report goes to stdout: a failed check closes it
with `error:`, and the fix for each check that did not pass is listed under `help`.

## Output

`hsctl` is written to be driven by an agent as much as by a person, so every command prints
one document to stdout: data in [TOON](https://github.com/toon-format/toon), a compact
notation that reads as text and parses as data, then `notices` and `help` lines, which are
plain sentences (`docs/adr/0005`). The surface banner stays on stderr.

- `hsctl` with no command prints its home view: what it is, the surface and account it is
  pointed at, the setup summary and the commands.
- A list is a table with its count (`count: 2 of 5 total`), and an empty result says so in
  words rather than printing nothing.
- A `help[N]:` block closes most documents with the next command to run; `notices[N]:` holds
  what a reader must not miss before acting.
- An error is on stdout too: `error:` says what went wrong, `code:` names the kind for a
  program to branch on, and `help` says how to fix it. The exit status is unchanged
  (see Export).
- An unknown flag is refused with the command's valid flags listed, and exits `2`.
- `hsctl <command> --help` lists every flag with its type and default, and examples.
- `hsctl --version` (or `-v`, `-V`) prints the bare version.

`skills/hsctl/SKILL.md` is an [Agent Skill](https://agentskills.io) that teaches an agent the
same conventions and the write rules before it runs anything. Copy the `skills/hsctl` folder
into your agent's skills folder to use it.

The codes are `usage` and `setup` (exit `2`); `protected` (exit `3`); and, for Hostaway
refusing or a write it did not keep (exit `1`), `auth`, `forbidden`, `not_found`, `rejected`,
`rate_limited`, `hostaway_down`, `unreachable`, `protocol`, `dropped` and `sent_unverified`.
An export that failed (`export_failed`) or could not be verified (`sent_unverified`) exits
`4` after a verified write with `--export`, or `1` for `hsctl export` alone.
A failed create or read-back carries its own reason as the code:
after `create_ambiguous` or `create_no_positive_id` a listing may exist, so look before
creating again.

## Reads

```sh
hsctl listings                              # ID, name, internal name, channel status
hsctl get 100001                            # one listing's key fields; --full for all
hsctl get 100001 --fields price,cleaningFee # exact fields, whole
hsctl get 100001 --json > listing.json      # every field as JSON, for a file
hsctl reservation-lookup --departure-start 2026-07-01 --departure-end 2026-07-31
hsctl reservations-created --since 2026-07-01T09:00:00 --json
hsctl calendar 100001 --start 2026-07-01 --end 2026-07-07
hsctl amenities --search wifi               # the account's amenity catalog
hsctl listing-amenities 100001              # one listing's amenities, resolved to names
```

`reservation-lookup` searches by check-out window, which is required and bounded; add
`--listing` to narrow it to one listing, or `--reservation-id` (repeatable) to name exact
reservations by their Hostaway or channel ID. It prints a table of the safe fields below
and a total per currency, with cancelled reservations on a line of their own; `--fields` picks columns among the safe fields only, and `--json`
prints them as JSON for another program.

`reservations-created --since` lists the reservations booked on or after the day of `--since`,
each with its booking date (`reservationDate`, which Hostaway keeps in UTC), with pagination and
notices in both TOON and JSON. A `--since` with a zone is read as its UTC day, and one without a
zone as UTC already. Hostaway is asked for its creation-date filter, but an account still on
Hostaway's previous reservations list query ignores that filter and returns every reservation,
so `hsctl` leaves out each one booked before that day and adds a notice saying Hostaway ignored
the filter and how many it left out. A reservation with no readable booking date is left out
and counted in a notice too. Filtering is by day, so results may precede a supplied time, and
changes during pagination can omit rows. The command stops after 20 pages or a bad cursor and
reports that results may be incomplete.

### Safe reservation fields

A reservation carries somebody else's name, email address and phone number, and a terminal is
scrolled back, piped and logged. So `reservation-lookup` prints an allowlist rather than
stripping a blocklist: `SAFE_RESERVATION_FIELDS` in `src/hostaway_cli/reservations.py` is the
whole of what an operator sees, and a field Hostaway adds later stays unprinted until somebody
puts it there on purpose.

| | |
| --- | --- |
| Identity | `id`, `reservationId`, `channelReservationId`, `channelName` |
| Listing | `listingMapId`, `listingName` |
| Stay | `arrivalDate`, `departureDate`, `status` |
| Booked | `reservationDate` |
| Money | `totalPrice`, `currency`, `currencyCode`, `paymentStatus` |

Guest name, guest email, phone and guest address are deliberately absent and must not be added.
The constant is exported from the package, so tooling built on `HostawaySession` can print the
same set.

## Writes

Every mutating command prints the before-and-after diff and sends nothing. `--apply` sends
it. If the change touches a **protected field** — one whose change moves money or bookings —
the command also needs `--allow-protected`, and without it exits non-zero with the protected
fields named and nothing sent (`docs/adr/0001`).

```sh
hsctl set 1001 --name "Villa Saka"                   # diff only, nothing sent
hsctl set 1001 --name "Villa Saka" --apply           # sent, then read back
```

The protected fields are one constant, `hostaway_cli.PROTECTED_FIELDS`:

| Protected | Ordinary |
| --- | --- |
| price, currency | channel markups |
| cleaning fee, damage deposit | minimum and maximum stay |
| commission / payout formula | arrival and departure closures, calendar notes |
| calendar availability | listing content, amenities, captions |
| deletion of a listing or a photo | |

The gate reads the change, not the command: `calendar-set --min-stay 3` is an ordinary write,
and the same command with `--blocked` is a protected one.

Every applied write is read back and compared field by field, because Hostaway can accept a
write, answer success and silently store none of it. A field that did not land is named and
the command exits non-zero. `applied` is printed only when the read-back shows the whole change:
for `calendar-set`, every day of the range.

```
readback[2]{field,result}:
  name,stored
  city,dropped
error: The read-back shows a different value for city.
code: dropped
help[1]:
  Run `hsctl get 1001 --fields name,city` to see what it carries before re-running
```

A read-back that fails, or that does not show the change, proves nothing either way. The field is
`unverified`, the command says `Sent, not verified` with the code `sent_unverified`, and it exits
`1`. An update that times out or meets a failure on Hostaway's side ends the same way. Look at what the listing carries before sending the write again.

```
readback[1]{field,result}:
  availability,unverified
error: "Sent, not verified: the read-back does not show availability. It shows 1 of the 3 days asked for. Whether the write landed is not known."
code: sent_unverified
help[1]:
  Run `hsctl calendar 1001 --start 2027-02-01 --end 2027-02-03` to see what it carries before re-running
```

### The commands

```sh
# Any listing field. The named options cover the common ones; --field reaches the rest
# under Hostaway's own wire key, protected fields included.
hsctl set 1001 --max-guests 8 --field externalListingName="Villa Saka" --apply
hsctl set 1001 --field price=575 --apply --allow-protected

# Amenities merge against the listing's current set, because a write replaces all of it.
hsctl amenities-set 1001 --add "Washing machine" --remove 11 --apply

# Stays, closures and notes are ordinary; availability is protected.
hsctl calendar-set 1001 --start 2026-08-01 --end 2026-08-31 --min-stay 3 --apply
hsctl calendar-set 1001 --start 2026-08-01 --end 2026-08-07 --blocked --apply --allow-protected

# Captions from a plan file: [{"id": 501, "caption": "Pool at dusk"}, ...]
hsctl captions 1001 captions.json --apply

# A new listing from a YAML draft, with the configured house defaults merged in.
# Every create carries a price, so every create is a protected write.
hsctl create draft.yaml --apply --allow-protected

# The same house defaults onto a listing that already exists, filling only what it
# does not already say.
hsctl backfill 1001 --apply
```

### Creating a listing

`hsctl create` builds a listing from a YAML draft and your own house defaults. The draft is
the property's facts; the configuration says what your account does with every listing. There
is no built-in fallback, so a create without `HSCTL_CONFIG` — or pointed at a file that is not
there — prints the error, exits `2` and sends nothing (`docs/adr/0002`).

```sh
export HSCTL_CONFIG=~/.config/hsctl/config.yaml
hsctl create draft.yaml                                     # the whole payload, nothing sent
hsctl create draft.yaml --apply --allow-protected           # POSTed once, then read back
```

The draft names catalog values rather than IDs, because an ID means nothing outside the
account that published it: `property_type`, each bed's `bed_type`, every entry in
`hostaway_amenities`, and `map_link_custom_field` are matched against your account's own
catalogs, whatever their case, and a numeric ID your catalog publishes is accepted too.
`property_type` and `hostaway_amenities` are optional; when absent the fields are left out of the payload.
`internalListingName` is the property name unless `listing_name_template` is set in the config (for example `"{portfolio}-{property_slug}"`).
`roomType` and `maxNights` are sent only if the draft (`room_type`, `max_stay`) or the config's `house_defaults` supplies them.
`tests/fixtures/villa-nira-draft.yaml` is a complete, invented example.

Before it sends, `create` reads the account and refuses a title a listing already carries: a
create cannot be retried or taken back, and two listings of one name read alike in every table
afterwards. It then prints the merged payload, names the money fields in it, and checks the
seven fields Hostaway needs to activate a listing. That completeness rule, including
`guestsIncluded` and `priceForExtraPerson`, is this tool's own opinion and is unverified against
Hostaway's API; supply them via `fees.extra_guest_after` and `fees.extra_guest_fee` in the draft.

Creating is a protected write. Every payload carries a price, a currency, a cleaning fee and a
deposit, and the gate reads the change rather than the command, so an applied create needs
`--allow-protected` as well as `--apply`. A create is also the one write that can be neither
retried nor taken back, which is the last place to make the second flag optional.

A draft the builder cannot map — a bed with no `room_id`, a `check_in` time that is not an
hour — is refused by name, exits `2` and sends nothing.

`create` takes no `--export`. A listing is exported once it is ready, with
`hsctl export <id> --apply`.

### Backfilling an existing listing

`hsctl backfill` writes the same house defaults onto a listing that is already there. It
reads the listing first and proposes only what the listing does not already say:

- a field already carrying the configured value is not a change, and never appears;
- a **fill-only-if-empty** field carrying anything at all is left alone and named, because a
  house default is a convention and an operator's edit is a decision. `--force` writes over
  them;
- empty means absent, `null`, blank text or an empty list. A `0` is an answer, not a gap.

```sh
hsctl backfill 1001                           # what it would write, nothing sent
hsctl backfill 1001 --apply                   # sent, then read back
hsctl backfill 1001 --force --apply           # the contact block too, over what is there
```

Like `create`, it refuses without `HSCTL_CONFIG`: there is no built-in house default to fall
back on (`docs/adr/0002`). A listing that already answers the whole configuration prints
`outcome: no change - nothing to send` and makes no request, `--apply` or not.

`--markups` adds the configured channel multipliers. They are **ordinary** fields — a markup
multiplies an amount rather than being one — so they need no `--allow-protected`; they are off
by default because a multiplier that rides along with a content backfill is not one you chose.
A house default that *is* a protected field, a cleaning fee say, still stops the command
without `--allow-protected`: the gate reads the change, not the command.

An optional draft adds the property's own facts a create has no place for — its Vrbo headline,
floor area, wifi network and bed configuration:

```sh
export HSCTL_WIFI_PASSWORD='...'
hsctl backfill 1001 draft.yaml --apply --export
```

The wifi password comes from `HSCTL_WIFI_PASSWORD` and the diff shows `***`. Without it a
draft naming a network still gets its dry run — you cannot approve a diff you cannot see
— but `--apply` refuses rather than publishing a network name with no password. A draft describing
no beds writes no `listingBedTypes` at all: that field replaces the whole set, so an empty
array would delete every bed.

`listingImages` is replace-semantics: the array sent becomes the whole photo set. `captions`
therefore rebuilds it from the live listing, and a plan that omits a live photo is asking for
that photo to be deleted — a protected change. A door code or wifi password is never accepted
on the command line, where it would survive in shell history: `--door-code` reads it from
`HSCTL_DOOR_CODE`, `backfill` reads the network password from `HSCTL_WIFI_PASSWORD`, and the
diff shows `***`.

On a channel-connected listing, read the diff field by field before applying: a saved edit can
propagate to Airbnb or Booking.com, and some fields lock on the channel side after the first
export. That is operator practice, not something the tool enforces.

## Export

A save is not an export. Hostaway stores an edit, but only booking settings reach a channel
on their own: listing content, amenities and captions stay invisible to guests until the listing
is **exported**. `hsctl export` is the one command whose effect lands past Hostaway, so it says
so every time and, like a write, sends nothing until `--apply`:

```sh
hsctl export 1001                    # says what it would do, sends nothing
hsctl export 1001 --apply            # queued; the channel reflects it in a few minutes
hsctl export 1001 --channel airbnb --apply
```

`--channel` takes `airbnb`, which is the whole of what Hostaway exposes to this client today.
Any other value is refused before a request is built.

Writes that change content take `--export`, which fires the export once the write has been
applied **and** read back:

```sh
hsctl set 1001 --description "..." --apply --export
hsctl amenities-set 1001 --add "Washing machine" --apply --export
hsctl captions 1001 captions.json --apply --export
```

A run carrying `--export` is channel-facing, and says so beside the diff rather than after the
fact: the notice naming the channel prints in the dry run, where `--apply` is still untyped.

`--export` never fires in a dry run — there is nothing saved to export — and never fires after a
read-back that found a dropped field or could not verify the write. `calendar-set` has no `--export`: availability, stays and
closures are booking settings, and those do reach a channel on their own.

If the write lands and the export then fails, the command says both, because the two ask for
different repairs — the listing is right on Hostaway and stale on the channel, and re-running the
write would fix nothing:

```
readback[1]{field,result}:
  description,stored
outcome: applied
error: "The write applied and was verified, then the export to airbnb failed: the listing is saved on Hostaway and stale on the channel."
code: export_failed
help[1]:
  Run `hsctl export 1001 --apply` to retry the export alone; re-running the write repairs nothing
```

That case exits `4`, its own code: `1` is Hostaway refusing, `2` is a setup problem, `3` is the
protected-field gate refusing to send. The `code:` line says the same in words.

An export that times out, meets a failure on Hostaway's side or gets an answer nobody can read may
still have gone. It ends in `sent_unverified` instead: exit `4` after a write that landed, `1` from
`hsctl export` alone. Look at the channel before exporting again.

## Trying it without a Hostaway account

`scripts/demo/` holds a local demo server with five invented villas, and the VHS tapes and
narration that record the CLI against it. Nothing there touches a real account, listing,
guest or price.

```sh
uv run python scripts/demo/fake_hostaway.py 8765 &
source scripts/demo/env.demo
uv run hsctl listings          # the banner must read "hsctl SANDBOX"
```

The base URL is what makes it a sandbox, so every command banners `SANDBOX` in front of
it. Two of the five villas are seeded short of one amenity (an invented example, not a recommended set), which is what the demo
audits and then fixes. See `scripts/demo/README.md`.

## Development

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer (`.python-version` pins 3.13 for local work).

```sh
uv sync
uv run hsctl --help
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

The same four checks run in GitHub Actions on every pull request, on Python 3.11 and 3.13.

- Tests are offline. A test that reaches a real Hostaway account is marked `live` and is skipped
  unless `HOSTAWAY_LIVE_TESTS=1` is set; CI never sets it.
- `tests/test_scrub.py` fails if any string in a maintainer-supplied denylist (see
  `tests/scrub_denylist.example.txt`) appears in a tracked file, so real account details stay
  out of the tree. The real-identifier check skips when no denylist is configured.

`CONTRIBUTING.md` has the whole of it: the seams tests are written at, the live-test opt-in
and what a pull request is expected to carry.

## Further reading

| | |
| --- | --- |
| `CONTEXT.md` | the vocabulary: what a listing, a surface, a protected field and a read-back are |
| `docs/architecture.md` | the command, session and transport layers, and what each one owns |
| `docs/adr/` | the decisions behind the safety model and the output |
| `CONTRIBUTING.md` | toolchain, checks, test seams, live tests |
| `SECURITY.md` | reporting a vulnerability, and what this tool promises |
| `CHANGELOG.md` | what has changed |

## Licence

MIT. See `LICENSE`.
