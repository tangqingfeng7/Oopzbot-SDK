from __future__ import annotations

from collections.abc import Iterator

from .models.attachment import ImageAttachment
from .models.segment import Image, ImageFile, Mention, MentionAll, Segment, Text


class RichText:
    """按顺序编辑图文消息，发送时用 *msg 展开为 SDK 消息段。"""

    def __init__(self, text: str = "") -> None:
        self.segments: list[Segment] = []
        self.text(text)

    def __iter__(self) -> Iterator[Segment]:
        return iter(self.segments)

    def text(self, text: str) -> RichText:
        """追加原文，保留已有的格式标记。"""
        if text:
            self.segments.append(Text(text))
        return self

    def _styled(self, text: str, mark: str) -> RichText:
        if mark in text:
            return self.text(text)
        if text:
            styled = "\n".join(f"{mark}{line}{mark}" if line else "" for line in text.split("\n"))
            self.segments.append(Text(styled, plain_text=text))
        return self

    def bold(self, text: str) -> RichText:
        return self._styled(text, "**")

    def italic(self, text: str) -> RichText:
        return self._styled(text, "*")

    def strikethrough(self, text: str) -> RichText:
        return self._styled(text, "~~")

    def underline(self, text: str) -> RichText:
        return self._styled(text, "<u>")

    def newline(self) -> RichText:
        return self.text("\n")

    def image(self, source: ImageFile | ImageAttachment | Image) -> RichText:
        """单独一行插图。发送时上传本地图片，已上传的附件直接复用。"""
        if self.segments and not self.segments[-1].to_message_text().endswith("\n"):
            self.newline()
        if isinstance(source, ImageAttachment):
            source = Image.from_attachment(source)
        self.segments.append(source if isinstance(source, Image) else Image.from_file(source))
        return self

    def mention(self, user_id: str) -> RichText:
        self.segments.append(Mention(user_id))
        return self

    def mention_all(self) -> RichText:
        self.segments.append(MentionAll())
        return self
