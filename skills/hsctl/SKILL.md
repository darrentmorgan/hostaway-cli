---
name: hsctl
description: >
  Operate one Hostaway account with the hsctl CLI: read listings, calendars, amenities and
  reservations, and make writes that are a dry run until applied and are read back after.
  Use when a task names Hostaway, a rental listing, its calendar, amenities, photo captions
  or reservations, and hsctl is installed or this repository is checked out.
---

# hsctl

`hsctl` prints one document to stdout: data in TOON first, then `notices[N]:` lines to
read before acting and `help[N]:` lines naming the next command. Those lines are plain
sentences, so decode only the TOON above them. The surface banner is on
stderr. From a clone of the repository, put `uv run` in front of every command.

## Find your bearings

```sh
hsctl                    # surface (LIVE or SANDBOX), account, setup summary, commands
hsctl doctor             # each setup check and its fix; calls Hostaway not at all
hsctl get --help         # any command's flags, types, defaults and examples
hsctl version            # the installed version, bare
```

`LIVE` means the real account. Say which surface you are on before you change anything.

A caller may put `--credentials-stdin` before a network command and send a JSON object
with string keys `account_id` and `secret_key` over non-terminal stdin, then close the
pipe. Never log the object or put its values in arguments or the environment. This input
does not fall back to environment credentials and its account ID is redacted in output.

## Reads

```sh
hsctl listings --fields city,price
hsctl get 1001                         # key fields; --full for all, --fields for some
hsctl get 1001 --json > listing.json   # every field as JSON, for a file or a program
hsctl calendar 1001 --start 2027-01-01 --end 2027-01-31
hsctl amenities --search pool
hsctl listing-amenities 1001
hsctl reservation-lookup --departure-start 2027-01-01 --departure-end 2027-01-31
hsctl reservations-created --since 2027-01-01T09:00:00 --json
```

The created-reservations command lists reservations booked on or after the UTC day of
`--since`, each with its `reservationDate` in UTC. When Hostaway ignores its creation filter,
`hsctl` leaves out the older reservations and a notice says so; reservations with no booking date
are left out and counted too. Filtering is by day, and pagination can miss changing reservations.
Always read its notices and pagination status.

A reservation shows only its safe fields. Guest name, email, phone and address are never
printed, and asking for one with `--fields` is refused.

## Writes

```sh
hsctl set 1001 --name "Villa Saka"
hsctl amenities-set 1001 --add "Washing machine"
hsctl calendar-set 1001 --start 2027-02-01 --end 2027-02-03 --min-stay 3
hsctl captions 1001 captions.json
hsctl create draft.yaml
hsctl backfill 1001
hsctl export 1001
```

1. Every write prints the listing, surface, account and what it would send (a `changes`
   table; `create` prints its `payload`), then stops with `outcome: dry run - nothing sent`.
   Show that to the person you work for. `export` prints the channel and stops the same way.
2. `--apply` sends it. The listing is then read back, and `readback` says `stored`,
   `dropped` or `unverified` for each field. Only `outcome: applied` means the whole change
   was seen on the listing; `unverified` means it was sent and nothing shows what came of it.
   An update that times out or fails on Hostaway's side stops there with `sent_unverified`.
3. A **protected field** (price, fees, availability, deleting a photo, every create) also
   needs `--allow-protected`. Add it only when the account owner approved that exact
   change. A refusal naming the flag is not an approval.
4. A save does not reach Airbnb. Once the person you work for wants guests to see it, add
   `--export` to the write or run `hsctl export 1001 --apply`.

## Errors

An error is on stdout: `error:` says what went wrong, `code:` names the kind, and `help`
says how to fix it. The exit status says which family it is in:

| Exit | Codes |
| --- | --- |
| `1` | `auth`, `forbidden`, `not_found`, `rejected`, `rate_limited`, `hostaway_down`, `unreachable`, `protocol`, `dropped`, `sent_unverified`, `export_failed` from `hsctl export` alone, and a failed create's or read-back's own reason |
| `2` | `usage`, `setup` |
| `3` | `protected` |
| `4` | after a write that landed: `export_failed`, or `sent_unverified` when the export may have gone |

After `dropped` or `sent_unverified`, do not send the write again: run the `help` command
to see what the listing carries now. After `create_ambiguous` or `create_no_positive_id`, a
listing may exist: look for its title with `hsctl listings` before creating again. After
`export_failed`, retry the export alone; a write before it is already saved. When an export
ends in `sent_unverified`, look at the channel before exporting again.
