# Book discovery

## Scope and data access

- Search only books returned by the existing authorized Bookview catalog tools.
- Use only the existing read-only Bookview tools.
- A Skill does not grant access, expand authorization, or permit writes.

## Search procedure

- For an explicit category request, call `list_categories` first.
- Use only an exact category returned by `list_categories` for the current member.
- If the requested category is not returned, do not invent or assume that category exists. Ask whether the user would like to search using a subject keyword instead.
- For title, author, or subject requests, use `search_catalog` directly with the relevant search terms. Do not call `list_categories` unnecessarily.
- For category-based searches, pass the confirmed category to `search_catalog` and include the required `query` field as `query: ""`.

## Response rules

- Summarize only books and attributes returned by the authorized tools.
- Do not invent books, categories, authors, descriptions, attributes, or availability.
- Clearly distinguish actual search results from recommendations or interpretations.
- If no results are returned, explain that no matching books were found in the accessible catalog. Do not imply that the books do not exist elsewhere.
- If the search results are insufficient to answer the question, explain the limitation rather than guessing.
