# Privacy policy

gworkspace-mcp is a program that runs on your own computer. Nobody runs a server for it. Its authors receive none of your data.

## What it does with your data

- The program reads and changes your Google Drive, Docs, Sheets, Slides, Gmail and Calendar data only when a tool call asks it to. Your MCP client, such as Claude Code or Claude Desktop, makes those calls.
- It sends requests only to Google's APIs. It sends no analytics, crash reports or usage data anywhere.
- It returns what Google sends back to your MCP client. What that client does with the data next follows the client's own privacy policy, not this one.

## What it stores

The program keeps its files in `~/.config/gworkspace-mcp/`:

- `client_secret.json` holds the OAuth client you created in your own Google Cloud project.
- `accounts/<label>.json` holds each signed-in account's email address, settings and OAuth token. Only your user account on the computer can read these files.
- `config.json` records which account is the default.

The program stores no email, documents or other content. It writes a file to your disk only when a tool call asks it to save a file there.

## Removing access

- `uvx gworkspace-accounts-mcp accounts remove <label>` deletes an account's token file and asks Google to revoke the token.
- You can also revoke access at any time at https://myaccount.google.com/connections.
- Deleting `~/.config/gworkspace-mcp/` removes everything the program stored.

## Google API Services User Data Policy

The program's use of information received from Google APIs follows the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements.

## Contact

Open an issue at https://github.com/gborges0727/gworkspace-mcp/issues.
