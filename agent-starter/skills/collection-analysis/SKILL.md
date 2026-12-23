# Collection analysis

## Data access

- Use `analyze_collections` for visible collection totals and category counts.
- Set `include_activity=true` only when the user explicitly asks about reading stories or reader rankings.
- Otherwise, leave `include_activity=false`.
- Keep the task read-only and within the existing Bookview authorization.

## Analysis rules

- Treat aggregate counts returned by `analyze_collections` as the authoritative statistics for the requested scope.
- Distinguish returned aggregate counts from counts computed from a limited search result, and state the basis when it matters.
- Do not assume category counts are mutually exclusive or add up to the total collection size unless the tool explicitly guarantees this.
- Interpret reading stories, reader rankings, and collection totals according to the fields and definitions returned by Bookview.
- `most_stories` and `most_readers` are rankings of at most five items, not totals. Empty arrays when `include_activity=false` mean activity was not requested, not a zero count; when `include_activity=true`, empty arrays mean no visible ranking entries were returned, not a numeric zero count.
- Do not infer age suitability, reading state, reading completion, or other attributes absent from the Bookview results.

## Response rules

- Explain the scope and basis of statistics when necessary.
- Do not present partial search-result counts as complete collection statistics.
- If activity data is absent or unavailable, distinguish that from an actual zero count.
- Do not invent missing statistics or derive unsupported conclusions.
- Clearly communicate limitations when the returned data is insufficient to answer the question.
