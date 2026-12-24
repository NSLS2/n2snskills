# jira-read and jira-write: site data

The scripts of both skills read these keys from `_site/nsls2.env` (data only,
one `KEY=value` per line, no secrets). The deployment renders them; each script
validates every value against a pattern and refuses to run if one is missing or
malformed.

| Key | Meaning | Check |
| --- | --- | --- |
| `JIRA_API_URL` | Jira Cloud gateway, `https://api.<atlassian host>/ex/jira/<cloud id>` | https, host under the Atlassian gov-cloud domains |
| `JIRA_BROWSE_URL` | where people open issues; used to print links | https, same domains |
| `JIRA_PROJECT` | project key, used to look up assignable users | 2 to 10 capitals or digits |
| `JIRA_DONE_STATUS` | name of the finished status, for `move --to done` | plain name |
| `JIRA_START_FIELD` | custom field id of the start date | `customfield_NNNN` |
| `JIRA_TOKEN_SUBPATH` | the user's Atlassian API token, below the credentials directory | relative path, no `..` |

Synthetic example:

```text
JIRA_API_URL=https://api.example.atlassian-us-gov-mod.com/ex/jira/00000000-0000-0000-0000-000000000000
JIRA_BROWSE_URL=https://example.atlassian-us-gov-mod.net
JIRA_PROJECT=ABC
JIRA_DONE_STATUS=Completed
JIRA_START_FIELD=customfield_10000
JIRA_TOKEN_SUBPATH=jira/token
```
