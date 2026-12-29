# Theseus

> Replace every plank. Same ship.

When an API changes, Theseus aims to move the affected software to the new version and show evidence that it still behaves the same.

**Status:** early. There is no working code here yet.

## The idea

1. **Describe the change:** old and new fields, changed behaviour, anything removed.
2. **Find the affected code**, and say "can't tell" when the answer isn't clear.
3. **Fix it** with an ordinary coding agent.
4. **Test it:** run the old and fixed code on the same varied inputs and compare the results.
5. **Hand over** a pull request with the evidence and a list of what wasn't covered. A person merges it.

The first thing to be built is step 4, the old-versus-fixed testing tool.

## Why the name

In the Ship of Theseus, every plank is replaced over time, and the question is whether it's still the same ship. API migrations raise the same question about your software.
