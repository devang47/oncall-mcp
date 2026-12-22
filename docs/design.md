# Design notes

## The server gathers evidence; the model reasons

`explain_incident` could have called an LLM and returned a diagnosis. Instead it returns numbers, times and grouped messages. The host already has a capable model with the user's context, so a second one would add cost, latency and a key to manage, and would make the output impossible to unit-test.

## Watching a real session changed the tools

The first version passed its unit tests. Then a real Claude session investigated an injected incident, and the transcript showed what the tests couldn't:

| What happened | Change |
|---|---|
| The model never saw the runbook. It was only an MCP resource, and nothing in that session let the model read resources | Added a `get_runbook` tool, and pointed to it from the server instructions |
| Errors had started, stopped and started again. `explain_incident` gave only the first start, so the model merged two incidents into one | It now returns each period above 5% |
| Values were rounded to 4 digits, which turned unix timestamps into nonsense | Large numbers keep their digits |
| The model made several extra queries to find out *when* a peak happened | Summaries include the time of the minimum and maximum |
| Error counts stopped at 200 with no warning | Results say when they are truncated |

On the same kind of incident, the investigation went from 11 tool calls to 5, and it now follows the runbook. That is one run each, so treat it as an illustration, not a benchmark.

## Bad evidence is worse than none

A model repeats whatever a tool tells it, so the tools have to be clear about what they don't know:

- **Data that stops isn't an ongoing incident.** If a failing service stops getting traffic, its last error rate stays at 40% forever. Every current value carries its time, and a gap ends a failure period.
- **Half the evidence beats none.** If Loki is down, `explain_incident` still returns the metrics, and lists what it couldn't fetch.
- **Cuts are visible.** Whenever a list is shortened, the result says so.

## Performance

Measured before and after, with everything on one laptop unless noted:

| | Before | After | Main change |
|---|---|---|---|
| Tool call to a remote HTTPS Prometheus | 945 ms | 211 ms | One shared HTTP client instead of one per request |
| `explain_incident`, local stack | 18 ms | 7.5 ms | Same |
| Container start to healthy, 1 CPU | 1.6 s | 0.7 s | Bytecode compiled into the image |
| A query matching 5,000 series | 441 MB of memory | 101 MB | Series limit sent to Prometheus, and a 5 MB response cap |
| Redacting one long unbroken log line | 7 s | under 20 ms | Bounded regex repeats, and a cap on input length |

The last one was a denial-of-service bug: anyone who could write a log line could stall the server for everyone. The timings predate the final round of tool changes, which added a few fields to the results.

## Authentication

The server uses FastMCP's OAuth proxy, with GitHub as the identity provider. Clients register themselves and sign in through the browser. Tokens issued to clients are the server's own, and GitHub's token never leaves it.

What needed adding on top:

- **An allowlist.** Without it, anyone with a GitHub account is a valid user.
- **Restricted callbacks.** Client registration is open by design. If any callback URL were accepted, an attacker could register their own site and need only one careless click on *Approve*.
- **A storage guard.** Registration writes to disk before anyone signs in, so a flood could fill the volume and lock everyone out. New sign-ins are refused while space is low, and existing users keep working.
- **Quiet logs.** At the usual log level, the HTTP libraries print full query strings and callback URLs, which can hold secrets and sign-in codes.

Prometheus and Loki are reached with the server's own read-only credentials. The user's token is never passed on.

## Left out on purpose

- **Write actions** such as silencing an alert. They would need separate scopes and a confirmation step.
- **More than one machine.** Sign-ins are stored on one volume. Scaling out needs shared storage such as Redis.
