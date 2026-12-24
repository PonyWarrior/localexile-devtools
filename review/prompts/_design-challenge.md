Independently challenge {{DESIGN}} for {{TASK}} in {{REPO}} at {{BASE}} before implementation. Read the actual callers and contracts. No edits, publication or delegation.

- Find the simplest design that meets the acceptance criteria. Identify unnecessary mechanisms, missing paths and incompatible assumptions.
- Trace a concrete failure sequence for each relevant high-risk boundary. Consider concurrent actors, partial completion, retry, unload, persistence, older consumers and client visibility. Identify who owns state and exactly when it can be committed safely.
- Return all material objections together with source locations, consequences, smallest corrections and checks that would distinguish the designs. Separate confirmed problems from open questions and say what evidence would settle them. If none, state what you checked.

This challenge never substitutes for either independent review of the finished diff.
