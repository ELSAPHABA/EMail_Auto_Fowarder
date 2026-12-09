# forwarder.py

import copy
import smtplib
import ssl
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape
from html.parser import HTMLParser

from config import NAVER_ID, NAVER_APP_PASSWORD, SMTP_HOST, SMTP_PORT


class _HTMLBodyStart(HTMLParser):
    """Find a real body tag, not a tag inside an HTML comment or script."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.body_end = None
        self.head_end = None
        self.html_end = None

    def handle_starttag(self, tag, attrs):
        line, column = self.getpos()
        position = (line, column + len(self.get_starttag_text()))
        if tag == "body" and self.body_end is None:
            self.body_end = position
        elif tag == "html" and self.html_end is None:
            self.html_end = position

    def handle_endtag(self, tag):
        if tag == "head" and self.head_end is None:
            self.head_end = self.getpos()


def _prepend_html(html, notice):
    parser = _HTMLBodyStart()
    parser.feed(html)
    parser.close()
    lines = html.split("\n")
    if parser.body_end is not None:
        line, column = parser.body_end
        offset = sum(len(item) + 1 for item in lines[:line - 1]) + column
        return html[:offset] + notice + html[offset:]
    if parser.head_end is not None:
        line, column = parser.head_end
        start = sum(len(item) + 1 for item in lines[:line - 1]) + column
        offset = html.find(">", start) + 1
        return html[:offset] + notice + html[offset:]
    if parser.html_end is not None:
        line, column = parser.html_end
        offset = sum(len(item) + 1 for item in lines[:line - 1]) + column
        return html[:offset] + notice + html[offset:]
    return notice + html


def _body_parts(part):
    """Visit only display bodies; leave attachments, related resources and signed parts alone."""
    if part.is_attachment() or part.get_filename() is not None:
        return []
    kind = part.get_content_type()
    if kind in ("text/plain", "text/html"):
        return [part]
    if not part.is_multipart():
        return []
    children = list(part.iter_parts())
    if kind == "multipart/alternative":
        return [body for child in children for body in _body_parts(child)]
    if kind == "multipart/related" and children:
        start = part.get_param("start")
        root = next((p for p in children if start and p.get("Content-ID") == start), children[0])
        return _body_parts(root)
    if kind == "multipart/mixed":
        for child in children:
            bodies = _body_parts(child)
            if bodies:
                return bodies
    return []


def _replace_body(part, text):
    # Re-encode only the changed text, keeping its other MIME headers/parameters.
    encoded = EmailMessage()
    encoded.set_content(text, subtype=part.get_content_subtype(),
                        charset="utf-8", cte="quoted-printable")
    part.set_payload(encoded.get_payload())
    if "Content-Type" not in part:
        part["Content-Type"] = encoded["Content-Type"]
    else:
        part.set_param("charset", "utf-8", replace=True)
    if "Content-Transfer-Encoding" in part:
        del part["Content-Transfer-Encoding"]
    part["Content-Transfer-Encoding"] = "quoted-printable"
    for name in ("Content-MD5", "Content-Length"):
        if name in part:
            del part[name]


def _mime_entity(msg):
    """Copy the MIME tree without reusing the original transport/authentication headers."""
    entity = copy.deepcopy(msg)
    for name in set(entity.keys()):
        if not name.lower().startswith("content-") or name.lower() == "content-length":
            del entity[name]
    return entity


def build_forward_message(msg, forward_to):
    """Build a forward without opening a network connection or modifying msg."""
    if not isinstance(msg, EmailMessage):
        from email import message_from_bytes
        msg = message_from_bytes(msg.as_bytes(), policy=policy.default)

    sender = str(msg.get("From", ""))
    date = str(msg.get("Date", ""))
    subject = str(msg.get("Subject", ""))
    notice = (f"자동 전달 메일\n\n원본 발신자: {sender}\n"
              f"원본 날짜: {date}\n원본 제목: {subject}\n\n----- 본문 -----\n\n")
    html_notice = ('<div style="font-family:Arial,sans-serif;font-size:14px;line-height:1.5;'
                   'padding:12px;border-bottom:1px solid #ccc;">'
                   '자동 전달 메일<br><br>'
                   f'원본 발신자: {escape(sender)}<br>'
                   f'원본 날짜: {escape(date)}<br>'
                   f'원본 제목: {escape(subject)}<br><br>----- 본문 -----</div>')

    entity = _mime_entity(msg)
    bodies = _body_parts(entity)
    try:
        # Decode every selected body before changing any part. Unknown/broken
        # charsets fall back to a separate notice rather than losing original data.
        decoded = [(part, part.get_content(errors="strict")) for part in bodies]
    except (LookupError, UnicodeError):
        decoded = []

    if decoded:
        for part, content in decoded:
            text = (_prepend_html(content, html_notice)
                    if part.get_content_type() == "text/html" else notice + content)
            _replace_body(part, text)
        fwd = entity
        if "Content-MD5" in fwd:
            del fwd["Content-MD5"]
    else:
        # Keep unsupported, attachment-only, signed or encrypted entities intact
        # as a separate MIME part, with the normal forwarding notice first.
        fwd = EmailMessage()
        fwd.set_content(notice, charset="utf-8")
        fwd.make_mixed()
        fwd.attach(entity)

    if "MIME-Version" not in fwd:
        fwd["MIME-Version"] = "1.0"
    fwd["From"] = NAVER_ID
    fwd["To"] = forward_to
    fwd["Subject"] = f"[FWD] {subject}"
    fwd["Date"] = formatdate(localtime=True)
    fwd["Message-ID"] = make_msgid()
    return fwd


def forward_mail(msg, forward_to):
    fwd = build_forward_message(msg, forward_to)
    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context) as smtp:
        smtp.login(NAVER_ID, NAVER_APP_PASSWORD)
        smtp.send_message(fwd)
