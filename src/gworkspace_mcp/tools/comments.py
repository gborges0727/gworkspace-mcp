"""Comment tools for any Drive file (Docs, Sheets, Slides, PDFs and others).

They use the Drive v3 comments and replies APIs, which require an explicit
`fields` parameter on every call.
"""

from ..context import resolve_file_id

USER_FIELDS = "author(displayName,emailAddress)"
REPLY_FIELDS = f"id,{USER_FIELDS},content,action,createdTime"
COMMENT_FIELDS = (f"id,{USER_FIELDS},content,quotedFileContent(value),resolved,createdTime,"
                  f"replies({REPLY_FIELDS})")


def _author(item: dict) -> str:
    author = item.get("author") or {}
    name = author.get("displayName") or "Unknown"
    email = author.get("emailAddress")
    return f"{name} <{email}>" if email else name


def compact_reply(reply: dict) -> dict:
    out = {"id": reply.get("id"), "author": _author(reply), "content": reply.get("content", "")}
    if reply.get("action"):
        out["action"] = reply["action"]
    return out


def compact_comment(comment: dict) -> dict:
    out = {"id": comment.get("id"), "author": _author(comment), "content": comment.get("content", ""),
           "resolved": bool(comment.get("resolved")), "createdTime": comment.get("createdTime")}
    quoted = (comment.get("quotedFileContent") or {}).get("value")
    if quoted:
        out["quotedText"] = quoted
    out["replies"] = [compact_reply(r) for r in comment.get("replies", [])]
    return out


def fetch_comments(drive, file_id: str, include_resolved: bool = False, limit: int = 50) -> list[dict]:
    """Page through comments until `limit` matching comments are collected."""
    collected: list[dict] = []
    token = None
    while len(collected) < limit:
        params = dict(fileId=file_id, pageSize=100, includeDeleted=False,
                      fields=f"comments({COMMENT_FIELDS}),nextPageToken")
        if token:
            params["pageToken"] = token
        page = drive.comments().list(**params).execute()
        for comment in page.get("comments", []):
            if include_resolved or not comment.get("resolved"):
                collected.append(compact_comment(comment))
        token = page.get("nextPageToken")
        if not token:
            break
    return collected[:limit]


def render_comments(comments: list[dict]) -> str:
    """Render compact comments as a Markdown `## Comments` section."""
    if not comments:
        return "## Comments\n\n(no comments)"
    lines = ["## Comments", ""]
    for c in comments:
        state = " (resolved)" if c.get("resolved") else ""
        lines.append(f"- {c['author']}{state}: {c['content']}")
        if c.get("quotedText"):
            lines.append(f"  - On text: \"{c['quotedText']}\"")
        for r in c.get("replies", []):
            action = f" [{r['action']}]" if r.get("action") else ""
            lines.append(f"  - Reply from {r['author']}{action}: {r['content']}")
    return "\n".join(lines)


def register(mcp, ctx):
    @ctx.tool(mcp)
    def drive_list_comments(file: str, include_resolved: bool = False, page_size: int = 50,
                      account: str | None = None) -> dict:
        """List comments on a Google Doc, Sheet, Slides deck or any other Drive file.

        `file` is a file ID or URL. Resolved comments are left out unless
        `include_resolved` is true. Returns up to `page_size` comments, each with id,
        author, content, quotedText (the text the comment is anchored to, when any),
        resolved, createdTime and replies (id, author, content, action). Use a comment's
        id with drive_reply_to_comment. `account` is a label or email from accounts_list.
        """
        comments = fetch_comments(ctx.service(account, "drive"), resolve_file_id(file),
                                  include_resolved, max(1, min(page_size, 500)))
        return {"comments": comments}

    @ctx.tool(mcp, writes=True)
    def drive_create_comment(file: str, content: str, account: str | None = None) -> dict:
        """Add a comment to a Drive file (Docs, Sheets, Slides, PDFs and others).

        The comment is unanchored: it applies to the whole file. Google's API cannot
        anchor a new comment to a passage of text in a Google Doc, so quote the passage
        in `content` when the comment is about specific text. `file` is a file ID or
        URL. `account` is a label or email from accounts_list and must not be read-only.
        """
        if not content.strip():
            raise ValueError("content must not be empty.")
        comment = ctx.service(account, "drive").comments().create(
            fileId=resolve_file_id(file), body={"content": content}, fields=COMMENT_FIELDS,
        ).execute()
        return compact_comment(comment)

    @ctx.tool(mcp, writes=True)
    def drive_reply_to_comment(file: str, comment_id: str, content: str = "", resolve: bool = False,
                         account: str | None = None) -> dict:
        """Reply to a comment on a Drive file, and optionally resolve it.

        `comment_id` comes from drive_list_comments. Pass `content` for the reply text,
        `resolve=True` to mark the comment resolved, or both. `file` is a file ID or
        URL. `account` is a label or email from accounts_list and must not be read-only.
        """
        if not content.strip() and not resolve:
            raise ValueError("Pass reply content, resolve=True, or both.")
        body: dict = {"content": content}
        if resolve:
            body["action"] = "resolve"
        reply = ctx.service(account, "drive").replies().create(
            fileId=resolve_file_id(file), commentId=comment_id, body=body, fields=REPLY_FIELDS,
        ).execute()
        return compact_reply(reply)
