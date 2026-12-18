from __future__ import annotations

import asyncio
import os
import struct
from copy import copy
from io import BytesIO
from typing import BinaryIO

import aiohttp
from PIL import Image as PillowImage, UnidentifiedImageError

from oopz_sdk import models
from oopz_sdk.exceptions import OopzApiError, OopzConnectionError
from oopz_sdk.models.segment import Image
from oopz_sdk.state import TTLCache
from oopz_sdk.transport.http import _build_timeout
from oopz_sdk.transport.proxy import build_aiohttp_proxy
from oopz_sdk.utils.image import read_image_bytes

from . import BaseService


def _image_info(payload: bytes) -> tuple[tuple[int, int], str, bool]:
    """从同一份图片头读取尺寸、格式和动图标记。"""
    try:
        with PillowImage.open(BytesIO(payload)) as source:
            ext = ".jpg" if source.format == "JPEG" else f".{source.format.lower()}"
            return source.size, ext, getattr(source, "is_animated", False)
    except (OSError, EOFError, ValueError, IndexError, struct.error, PillowImage.DecompressionBombError) as exc:
        raise UnidentifiedImageError("cannot decode image header") from exc


class Media(BaseService):
    """Media upload capabilities."""

    def __init__(self, owner, config, transport, signer, cache):
        super().__init__(owner, config, transport, signer, cache)
        # Oopz 的下载地址包含签名，无法从 file_key 拼出可用的图片 URL。
        self.images: TTLCache[Image] = TTLCache()

    def remember_images(self, message: models.Message) -> None:
        reference = message.reference_message
        items = reference.get("attachments") if isinstance(reference, dict) else None
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and str(item.get("attachmentType")).upper() == "IMAGE":
                    self._remember_image(models.ImageAttachment.model_validate(item))
        for attachment in message.attachments:
            if isinstance(attachment, models.ImageAttachment):
                self._remember_image(attachment)

    @staticmethod
    def _fill_missing(image: Image | models.ImageAttachment, source: Image) -> None:
        for field in ("width", "height", "file_size"):
            if getattr(image, field) <= 0:
                setattr(image, field, getattr(source, field))
        for field in ("url", "animated", "display_name", "preview_file_key", "hash"):
            if not getattr(image, field):
                setattr(image, field, getattr(source, field))

    def _remember_image(self, attachment: models.ImageAttachment) -> None:
        if not attachment.file_key:
            return
        # 在解析消息段前补上附件信息，转发到其他客户端时也能保留动图信息。
        if known := self.images.get(attachment.file_key):
            self._fill_missing(attachment, known)
        if attachment.url:
            # 再次收到同一张图时，从这次接收起计时。
            self.images.set(attachment.file_key, Image.from_attachment(attachment))

    async def _download_image(self, url: str) -> bytes:
        # 图片地址可能来自外部站点，下载时不用网关的请求头和 Cookie。
        timeout = _build_timeout(self._config.request_timeout)
        proxy = build_aiohttp_proxy(url, self._config.proxy)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, proxy=proxy) as response:
                    if response.status != 200:
                        raise OopzApiError("图片下载失败", status_code=response.status)
                    return await response.read()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise OopzConnectionError(f"图片下载失败: {exc}") from exc

    async def resolve_image(self, image: Image) -> Image:
        """复用已知图片。只有 URL 时下载原图，缺少尺寸时读取图片头。"""
        if image.has_file and not image.is_uploaded:
            return image
        # 上传结果优先，缓存中不保留本地文件或文件流。
        image = copy(image)
        image.file = None
        known = self.images.get(image.file_key) if image.file_key else None
        if known:
            self._fill_missing(image, known)
        if not image.url:
            raise ValueError("Unknown image file_key. Supply the signed image URL or a local file.")
        if not image.file_key:
            image.file = await self._download_image(image.url)
            return image

        if image.width <= 0 or image.height <= 0:
            content = await self._download_image(image.url)
            (image.width, image.height), _, animated = await asyncio.to_thread(_image_info, content)
            image.file_size = len(content)
            image.animated |= animated
            # 下载期间可能从网关或历史查询收到更新的签名及附件信息。
            latest = self.images.get(image.file_key)
            if latest is not None and latest != known:
                merged = copy(latest)
                self._fill_missing(merged, image)
                known, image = latest, merged
        if known is None or image.url != known.url:
            self.images.set(image.file_key, image)
        elif image != known:
            self.images.replace(image.file_key, known, image)
        return image

    async def prepare_image(self, image: Image) -> Image:
        """复用已上传的图片，或上传本地文件和网络图片，返回可发送的图片段。"""
        image = await self.resolve_image(image)
        if image.file is None:
            return image

        def read_image():
            payload, filename = read_image_bytes(image.file)
            return payload, filename, _image_info(payload)

        payload, filename, (size, ext, animated) = await asyncio.to_thread(read_image)
        if image.width > 0 and image.height > 0:
            size = image.width, image.height
        display_name = image.display_name or filename
        # 插件上传图片字节或网络图片时，默认文件名可能是 image.png。
        if ext == ".gif" and not display_name.lower().endswith(ext):
            display_name = os.path.splitext(display_name)[0] + ext
        uploaded = await self.upload_bytes(
            payload, file_type="IMAGE", ext=ext, animated=image.animated or animated,
            display_name=display_name, image_size=size,
        )
        return Image.from_uploaded(
            file_key=uploaded.file_key, url=uploaded.url, width=size[0], height=size[1],
            file_size=uploaded.file_size, animated=uploaded.animated, display_name=uploaded.display_name,
        )

    async def upload_bytes(
            self,
            payload: bytes,
            file_type: str,
            ext: str,
            animated: bool = False,
            display_name: str = "",
            *,
            image_size: tuple[int, int] | None = None,
    ) -> models.UploadedFileResult:
        """上传 bytes，已知图片宽高时可传入 image_size。"""
        if not payload:
            raise ValueError("upload payload is empty")

        file_type = file_type.strip().upper()
        display_name = display_name or "image"
        if file_type != "IMAGE":
            image_size = None
        elif image_size is None:
            image_size, _, detected = await asyncio.to_thread(_image_info, payload)
            animated |= detected
        else:
            width, height = image_size
            if width <= 0 or height <= 0:
                raise ValueError("image_size must contain a positive width and height")

        ticket_data = await self._request_data(
            "PUT",
            "/rtc/v1/cos/v1/signedUploadUrl",
            body={"type": file_type, "ext": ext},
        )
        ticket = models.UploadTicket.from_api(ticket_data)

        resp = await self.transport.request_raw(
            "PUT",
            ticket.signed_url,
            data=payload,
            headers={"Content-Type": "application/octet-stream"},
        )
        if resp.status_code not in (200, 201):
            raise OopzApiError(
                f"文件上传失败: {resp.text}",
                status_code=resp.status_code,
            )

        if image_size is not None:
            self.images.set(ticket.file_key, Image(
                file_key=ticket.file_key, url=ticket.url, animated=animated,
                width=image_size[0], height=image_size[1],
                file_size=len(payload), display_name=display_name,
            ))
        return models.UploadedFileResult.from_manually(
            ticket.file_key,
            ticket.url,
            file_type,
            display_name,
            len(payload),
            animated,
        )

    async def upload_file(
            self,
            file: str | bytes | bytearray | memoryview | BinaryIO | os.PathLike[str],
            file_type: str,
            ext: str,
            animated: bool = False,
            display_name: str = "",
    ) -> models.UploadedFileResult:
        """上传文件并返回附件模型。支持本地路径、bytes、base64、file-like。"""
        payload, filename = await asyncio.to_thread(read_image_bytes, file)

        return await self.upload_bytes(
            payload,
            file_type=file_type,
            ext=ext,
            animated=animated,
            display_name=display_name or filename,
        )

