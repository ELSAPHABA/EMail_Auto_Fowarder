import os
import unittest
from email import message_from_bytes, policy
from email.message import EmailMessage
from unittest.mock import patch

# Synthetic configuration only: no network or real credentials.
with patch.dict(os.environ, {
    "NAVER_ID": "forwarder@example.com",
    "NAVER_APP_PASSWORD": "test-only",
    "FORWARD_TO": "receiver@example.net",
    "TARGET_SENDERS": "sender@example.org",
}):
    from forwarder import build_forward_message, forward_mail


class ForwarderTests(unittest.TestCase):
    def original(self, subject="테스트 <제목>"):
        msg = EmailMessage()
        msg["From"] = "테스트 <sender@example.org>"
        msg["To"] = "original@example.com"
        msg["Subject"] = subject
        msg["Date"] = "Wed, 09 Dec 2026 12:00:00 +0000"
        msg["Message-ID"] = "<original@example.org>"
        msg["DKIM-Signature"] = "test-signature"
        msg["Return-Path"] = "<bounce@example.org>"
        msg["Received"] = "from original.example.org"
        return msg

    def forward(self, original):
        raw = original.as_bytes(policy=policy.SMTP)
        result = build_forward_message(original, "receiver@example.net")
        self.assertEqual(original.as_bytes(policy=policy.SMTP), raw)
        return message_from_bytes(result.as_bytes(policy=policy.SMTP), policy=policy.default)

    def test_plain(self):
        original = self.original()
        original.set_content("일반 본문")
        result = self.forward(original)
        self.assertEqual(result.get_content_type(), "text/plain")
        self.assertIn("일반 본문", result.get_content())
        self.assertIn("원본 발신자:", result.get_content())

    def test_html_only_and_headers(self):
        original = self.original()
        original.set_content('<!DOCTYPE html><html><head><style>p{color:red}</style></head><body class="mail"><p>테스트 본문</p></body></html>', subtype="html")
        result = self.forward(original)
        html = result.get_content()
        self.assertEqual(result.get_content_type(), "text/html")
        self.assertIn('<body class="mail"><div', html)
        self.assertIn("<p>테스트 본문</p>", html)
        self.assertIn("p{color:red}", html)
        self.assertIn("&lt;제목&gt;", html)
        self.assertEqual(result["From"], "forwarder@example.com")
        self.assertEqual(result["To"], "receiver@example.net")
        self.assertEqual(result["Subject"], "[FWD] 테스트 <제목>")
        self.assertNotEqual(result["Message-ID"], original["Message-ID"])
        for name in ("DKIM-Signature", "Return-Path", "Received"):
            self.assertNotIn(name, result)

    def test_alternative(self):
        original = self.original()
        original.set_content("plain")
        original.add_alternative("<p>HTML</p>", subtype="html")
        result = self.forward(original)
        self.assertEqual(result.get_content_type(), "multipart/alternative")
        for kind in ("plain", "html"):
            self.assertIn("자동 전달 메일", result.get_body((kind,)).get_content())
        self.assertIn("<p>HTML</p>", result.get_body().get_content())

    def test_nested_related_and_attachments(self):
        original = self.original()
        original.set_content("plain")
        original.add_alternative('<img src="cid:logo@example.org">', subtype="html")
        html = original.get_payload(1)
        html.add_related(b"\x89PNG\x00", maintype="image", subtype="png", cid="<logo@example.org>")
        original.add_attachment(b"%PDF-1.7\x00", maintype="application", subtype="pdf", filename="한글.pdf")
        original.add_attachment("text attachment", filename="notes.txt")
        result = self.forward(original)
        self.assertEqual([p.get_content_type() for p in result.walk()], [p.get_content_type() for p in original.walk()])
        self.assertIn('cid:logo@example.org', result.get_body(("html",)).get_content())
        image = next(p for p in result.walk() if p.get_content_type() == "image/png")
        self.assertEqual(image["Content-ID"], "<logo@example.org>")
        self.assertEqual(image.get_payload(decode=True), b"\x89PNG\x00")
        pdf, notes = list(result.iter_attachments())
        self.assertEqual(pdf.get_filename(), "한글.pdf")
        self.assertEqual(pdf.get_payload(decode=True), b"%PDF-1.7\x00")
        self.assertEqual(notes.get_content().strip(), "text attachment")

    def test_related_explicit_root(self):
        original = self.original()
        original.make_related()
        original.set_param("start", "<body@example.org>")
        image = EmailMessage()
        image.set_content(b"image", maintype="image", subtype="png", cid="<image@example.org>")
        html = EmailMessage()
        html.set_content('<p>body</p>', subtype="html", cid="<body@example.org>")
        original.attach(image)
        original.attach(html)
        result = self.forward(original)
        self.assertEqual(result.get_param("start"), "<body@example.org>")
        self.assertIn("자동 전달 메일", result.get_body(("html",)).get_content())
        self.assertEqual(result.get_payload(0).get_payload(decode=True), b"image")

    def test_non_utf8_and_transfer_encoding(self):
        for charset, text in (("iso-8859-1", "café"), ("euc-kr", "한글")):
            for cte in ("base64", "quoted-printable"):
                with self.subTest(charset=charset, cte=cte):
                    original = self.original()
                    original.set_content(text, charset=charset, cte=cte)
                    result = self.forward(original)
                    self.assertIn(text, result.get_content())
                    self.assertEqual(result.get_content_charset(), "utf-8")

    def test_unknown_charset_fallback(self):
        original = self.original()
        original.set_content("original", cte="base64")
        original.set_param("charset", "unknown-charset")
        result = self.forward(original)
        self.assertEqual(result.get_content_type(), "multipart/mixed")
        self.assertEqual(result.get_payload(1).get_content_charset(), "unknown-charset")
        self.assertEqual(result.get_payload(1).get_payload(decode=True), original.get_payload(decode=True))

    def test_signed_structure_not_edited(self):
        original = self.original()
        original.set_type("multipart/signed")
        original.set_param("protocol", "application/pgp-signature")
        body = EmailMessage()
        body.set_content("signed body")
        signature = EmailMessage()
        signature.set_content(b"signature", maintype="application", subtype="pgp-signature")
        original.attach(body)
        original.attach(signature)
        result = self.forward(original)
        signed = result.get_payload(1)
        self.assertEqual(signed.get_content_type(), "multipart/signed")
        self.assertEqual(signed.get_payload(0).get_content().strip(), "signed body")
        self.assertEqual(signed.get_payload(1).get_payload(decode=True), b"signature")

    def test_attachment_only(self):
        original = self.original()
        original.set_content(b"binary", maintype="application", subtype="octet-stream", filename="data.bin")
        result = self.forward(original)
        self.assertIn("자동 전달 메일", result.get_payload(0).get_content())
        self.assertEqual(result.get_payload(1).get_payload(decode=True), b"binary")
        self.assertEqual(result.get_payload(1).get_filename(), "data.bin")

    def test_smtp_mock(self):
        original = self.original()
        original.set_content("<p>HTML</p>", subtype="html")
        with patch("forwarder.smtplib.SMTP_SSL") as smtp:
            forward_mail(original, "receiver@example.net")
            sent = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
            self.assertEqual(sent.get_content_type(), "text/html")
            self.assertEqual(sent["To"], "receiver@example.net")


if __name__ == "__main__":
    unittest.main()
