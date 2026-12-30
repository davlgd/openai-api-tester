# Can another maintainer reproduce the finding?

**Independent trial pending.** The automated exercises below use isolated inputs and environments. A person outside the implementation still needs to try the [case instructions](sharing.md#receive-a-case).

## Automated checks

| Question | Result in the synthetic exercise |
| --- | --- |
| Can a clean install replay without the source? | The package check removes the raw recording, blocks sockets and replays the generated case. |
| Do the browser and the command agree? | The local capture test compares the full report on identical bytes, including both byte ranges. |
| Can event numbers move? | In the converter fixture, events 2 and 6 conflict. In the reduced case, events 3 and 4 establish the same relationship. |
| Can the example misrepresent a call? | A proposed reduction that changes the item type or call identity relationship is withheld. |
| Can the fixture distinguish a repair? | The harness supplies two expected item and index pairs. A converter putting both items in slot zero fails. Preserving both positions passes. |

The [converter exercise](../tests/test_handoff.py) chooses expectations before conversion. Its comparison covers two item identities and positions. It does not cover lost argument fragments, a client implementation or a full regression job.

The [full regression exercise](verify.md#read-the-matrix) extends this check to fresh output, lost calls, swapped arguments, truncation and the completed response. Two harnesses must obtain the same results. The human handoff remains a separate trial.

## What to record in a human trial

Give the participant an installed command, the public instructions and only `case.json`. Start timing when they receive the case. Stop when they explain why the later opening conflicts with the earlier one. Record elapsed time, unsuccessful attempts, any help, and where the instructions were unclear.

| Observation | Status |
| --- | --- |
| First useful diagnosis | Pending |
| Unassisted completion | Pending |
| Time and help required | Pending |

Keep identities, private recordings, tool inputs and infrastructure details out of the notes. Record a failed trial as a failed trial. The current case format deliberately omits the original positions and cannot represent every pair of functions. The separate report carries source positions when the reporter chooses to share them.
