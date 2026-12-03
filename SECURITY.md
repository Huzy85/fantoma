# Security

## Reporting a problem

Email support@steamvibe.com with "Fantoma security" in the subject. Please do not open a public issue for something that could be used against people running Fantoma.

Say which version you tested, what you did, and what happened. A page or a short script that shows the problem helps most.

Fantoma is a one-person project, so a reply can take a few days. Fixes go out as a normal release with a note in the changelog, and you are credited there unless you ask not to be.

## Supported versions

Only the latest release on PyPI gets fixes.

## What counts

Fantoma opens pages it does not control and hands their text to a model, so these are the cases that matter most:

- text on a page that makes the agent do something the task did not ask for
- a secret typed on, or sent to, a site it was not scoped to
- a request reaching a private address, a local file, or a host outside the allowed list in strict mode
- the HTTP or MCP server answering a caller it should have refused
- a saved session that can be read without its key

The defences in place are described in the README under "Scoped secrets" and "Security".

## What does not

A site detecting or blocking the browser is a bug, not a security problem. Open a normal issue for that.
