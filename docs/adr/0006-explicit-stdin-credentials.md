---
status: accepted
---
# Credentials may be supplied explicitly through stdin

The environment remains the default credential source. A caller that cannot place
secrets in environment variables or command arguments may select
`--credentials-stdin` before a network command and pass a JSON object through a
non-terminal pipe. The object contains exactly `account_id` and `secret_key`, each
a nonempty string. hsctl reads at most 16,384 characters and refuses malformed,
ambiguous or missing input rather than falling back to environment credentials.

Neither supplied value is printed. The banner still identifies the surface from the
base URL, but redacts the supplied account ID. The account label in command output
is redacted for this input path as well. `doctor` and the home view still inspect
the environment and do not accept the flag. The stdin path does not load `.env`;
nonsecret base URL and token-cache configuration come from the process environment.
The caller is responsible for closing
the input pipe, protecting both ends and not logging the JSON. The optional token
cache retains its account binding and owner-only permissions. This decision
supersedes the environment-only source rule in 0003; its token-cache rules remain.
