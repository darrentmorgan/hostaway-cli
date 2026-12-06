---
status: accepted
---
# Every command answers on stdout in TOON, with its next steps and its errors

`hsctl` is driven by AI agents as often as by a person at a terminal, and an agent reads
stdout and nothing else. So every command writes one document to stdout in
[TOON](https://github.com/toon-format/toon), a compact notation that costs an agent fewer
tokens than JSON and reads like YAML to a person: the data, then `notices[N]:` for anything
the reader should weigh, then `help[N]:` for the commands worth running next. Those two
blocks hold sentences, one per line, as the AXI conventions write them: a program decodes
the TOON above them and reads them as text. A refusal is
part of the same document - `error:`, `code:` and the hint that fixes it - rather than a box
on stderr, and so is a usage mistake: an unknown flag is answered with the flags the command
does accept. `hsctl` with no command shows where it is pointed and whether the setup is
complete, read from the environment alone.

Four things stay as they were. The surface banner stays on stderr (`docs/adr/0004`): it is
said to the person at the terminal, and stdout says the same account and surface at the top
of every write. The exit codes stay as the contract: `code:` names the failure more
precisely than the exit code does, never replaces it. A write's diff is printed in full, never shortened, and is
printed before anything is sent. And no hint is a command carrying `--allow-protected`:
that flag stands for the account owner's approval (`docs/adr/0001`), and a reader handed it
ready to run is one keystroke from sending a change nobody approved.

`get --json` and `reservation-lookup --json` keep JSON for a file or another program.

An agent learns the tool before it runs it from `skills/hsctl/SKILL.md`, a static Agent
Skill that the documentation tests hold to the published command set and options. `hsctl`
installs no session hook: a hook loads on every session, and a tool that can reach a live
account should be picked up when a task names it, not before.
