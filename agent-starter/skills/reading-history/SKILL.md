# Reading history

## Data access

- Use `analyze_reading_history` only for the currently authenticated member's own records.
- Visitors do not have personal reading history.
- Use only the existing delegated Bookview read authorization.
- A Skill does not add authorization or permit access to another member's records.

## Interpretation rules

- Distinguish `started`, `finished`, and other event types exactly as returned by Bookview.
- Use returned dates as provided. Do not infer missing events, dates, reading progress, or completion status.
- Do not treat event types as current reading states unless Bookview explicitly defines them that way.
- The capability returns at most 20 latest items and a separate `total`; when `total` exceeds the returned item count, do not treat the item list as complete.
- An empty result means no records were returned within the accessible query scope. It does not prove that the member has never read any books.
- An empty result alone cannot establish whether the requester is a visitor or a member with no records. Describe only that no records were returned within the accessible scope.

## Privacy rules

- Treat reading history as private evidence.
- Include only details relevant to the authenticated member's question.
- Never expose one member's reading history as another person's data.
- Do not disclose private reading records to visitors or other members.

## Response rules

- Clearly distinguish recorded events from conclusions or interpretations.
- Do not invent missing reading activity or progress.
- If the returned records are insufficient to answer the question, explain the limitation.
- Do not modify, create, or delete reading records. This Skill is strictly read-only.
