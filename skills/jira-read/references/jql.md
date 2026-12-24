# Useful JQL for `jira_read.py search` and `export`

Replace `ABC-100` and `ABC` with real keys. JQL always needs a restriction (a
parent, project or assignee).

## An initiative, epic or person

| Question | JQL |
| --- | --- |
| Children of an epic or initiative | `parent = ABC-100 ORDER BY key ASC` |
| Open children of an epic | `parent = ABC-100 AND statusCategory != Done ORDER BY duedate ASC` |
| My open work | `assignee = currentUser() AND statusCategory != Done ORDER BY duedate ASC, key ASC` |
| Someone's open work | `assignee = "alice@example.org" AND statusCategory != Done` (find the account with `user`) |
| Unassigned open work under an epic | `parent = ABC-100 AND assignee is EMPTY AND statusCategory != Done` |

## Dates and activity

| Question | JQL |
| --- | --- |
| Overdue, open | `project = ABC AND duedate < now() AND statusCategory != Done ORDER BY duedate ASC` |
| Due in the next two weeks | `project = ABC AND duedate >= now() AND duedate <= 14d AND statusCategory != Done` |
| Due on a given day | `project = ABC AND duedate = "2027-01-15"` |
| Updated recently | `project = ABC AND updated >= -2d ORDER BY updated DESC` |
| Completed recently | `project = ABC AND status changed to Completed after -7d` |
| No due date | `parent = ABC-100 AND duedate is EMPTY AND statusCategory != Done` |

## Text and labels

| Question | JQL |
| --- | --- |
| Summary or description mentions a word | `project = ABC AND text ~ "word" ORDER BY updated DESC` |
| Summary mentions a word | `project = ABC AND summary ~ "word"` |
| Has a label | `project = ABC AND labels = "ops" AND statusCategory != Done` |
| Of a type | `project = ABC AND issuetype = Epic AND statusCategory != Done` |

## Tips

- Quote values with spaces or dashes: `status = "In Progress"`.
- `statusCategory != Done` means "not finished" whatever the project calls its
  finished status.
- `~` is a word search and is not case sensitive; it ignores punctuation, so
  searching for a key or a path may match more than you expect.
- To check that a query is what you meant, run it with `--max 5` first.
