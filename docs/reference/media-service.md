# Media Service

`client.media` 和 `bot.media` 可以上传图片，返回 `UploadedFileResult`。

## 复用图片

同一客户端可以用 `file_key` 复用最近上传或收到的图片。读取历史消息、引用原文和私信会话预览时，SDK 也会缓存其中的图片附件。缓存最多保留 1000 条，有效期从最近一次上传、收到或查询到该图片起算 5 分钟。只用 `file_key` 发送时，即使需要下载图片补全尺寸，也不会延长有效期。

同一个 `file_key` 传入新的签名 URL 后，后续发送会使用新地址。收到消息或读取历史时，附件缺少的宽高、文件大小、动图标记、文件名和预览图信息会从缓存中补上。跨进程或缓存过期后，需要提供有效的签名 URL。

缺少图片尺寸时，SDK 会下载图片读取宽高。下载期间如果收到或查到同一张图的新签名地址，本次发送和后续复用都使用新地址。下载结果只补充缺少的图片信息，保留新附件的有效期。

`await client.media.prepare_image(image)` 接受 `Image`，返回带 `file_key`、签名地址和尺寸的图片段。上传本地文件、图片字节或网络图片时会识别实际格式和动图标记，同时保留调用方指定的有效宽高。已上传的图片可直接复用。消息发送和 OneBot v12 的 `upload_file` 共用这套处理。

`Image` 同时带有本地文件、`file_key` 和 `url` 时，SDK 优先使用上传结果，无需再次读取本地文件。只有外部图片地址时，传 `Image(url="https://example.com/cover.png")`，发送时会下载并上传到 Oopz。

下载图片时沿用客户端设置的代理和超时，使用独立会话，不携带网关请求头和 Cookie。需要下载读取尺寸时，SDK 在成功读取图片宽高后才缓存发送参数。图片下载失败或文件损坏时，可以用有效地址重新发送。

```python
from oopz_sdk.models.segment import Image

uploaded = await client.media.upload_file("cover.png", file_type="IMAGE", ext="png")
await client.messages.send_message(Image(file_key=uploaded.file_key), area=area, channel=channel)
```

---

## `upload_file(file, file_type, ext, animated=False, display_name="")`

读取图片输入并上传，返回 `UploadedFileResult`。

!!! warning "提示"
    目前Oopz平台仅支持图片上传，`file_type` 需要传 `IMAGE`。

```python
uploaded = await client.media.upload_file(
    file="./demo.png",
    file_type="IMAGE",
    ext="png",
    display_name="demo.png",
)

print(uploaded.file_key)
print(uploaded.url)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `file` | `ImageInput` | 是 | - | 图片输入。支持本地路径、`os.PathLike`、图片 bytes / `bytearray` / `memoryview`、base64 字符串、`data:image/...;base64,...` 和 file-like 对象。 |
    | `file_type` | `str` | 是 | - | 图片传 `IMAGE`，SDK 会去除首尾空白并转成大写。 |
    | `ext` | `str` | 是 | - | 文件扩展名，例如 `png`、`jpg`、`.png`。该值会原样传给上传 ticket 接口。 |
    | `animated` | `bool` | 否 | `False` | 是否为动画图片或动态资源。 |
    | `display_name` | `str` | 否 | `""` | 展示文件名。不传时会使用输入中的文件名提示；纯 bytes / base64 默认使用 `image`。 |

    `ImageInput` 对应 `str | bytes | bytearray | memoryview | BinaryIO | os.PathLike[str]`。当 `file` 是字符串时，SDK 会优先按本地路径读取；如果不是存在的路径，再尝试按 base64 / data URL 解码。

=== "返回值"

    返回：`UploadedFileResult`。

    对应模型：`oopz_sdk.models.UploadedFileResult`

    | 字段 | 类型 | 默认值 | 说明 |
    | --- | --- | --- | --- |
    | `file_key` | `str` | `""` | 上传后的文件 key。发送图片消息时会放进图片占位文本或附件信息中。 |
    | `url` | `str` | `""` | 文件访问 URL。 |
    | `file_type` | `str` | `""` | 文件类型。模型会统一转成大写。 |
    | `display_name` | `str` | `""` | 展示文件名。`upload_file()` 中默认使用输入里的文件名提示；没有文件名时使用 `image`。 |
    | `file_size` | `int` | `0` | 文件大小，单位为 bytes。 |
    | `animated` | `bool` | `False` | 是否为动画图片或动态资源。 |

=== "异常"

    可能抛出的异常：

    | 场景 | 异常 |
    | --- | --- |
    | 上传 ticket 响应格式不是字典 | `OopzApiError` |
    | 上传 ticket 缺少 `file`、`signedUrl` 或 `url` | `OopzApiError` |
    | `os.PathLike` 路径不存在或文件无法读取 | `FileNotFoundError` / `OSError` |
    | `str` 既不是已有路径，也不是合法 base64 / data URL | `ValueError` |
    | 图片输入类型不支持 | `TypeError` |
    | 文件 PUT 上传失败 | `OopzApiError` |

---

## `upload_bytes(payload, file_type, ext, animated=False, display_name="", *, image_size=None)`

上传已经读入内存的 bytes，并返回 `UploadedFileResult`。

```python
from pathlib import Path

payload = Path("./demo.png").read_bytes()

uploaded = await client.media.upload_bytes(
    payload,
    file_type="IMAGE",
    ext=".png",
    display_name="demo.png",
)
```

=== "参数"

    | 参数 | 类型 | 必填 | 默认值 | 说明 |
    | --- | --- | --- | --- | --- |
    | `payload` | `bytes` | 是 | - | 要上传的文件内容，不能为空。 |
    | `file_type` | `str` | 是 | - | 文件类型。当前图片消息主要使用 `IMAGE`。 |
    | `ext` | `str` | 是 | - | 文件扩展名，例如 `png`、`jpg`、`.png`。 |
    | `animated` | `bool` | 否 | `False` | 是否为动画图片或动态资源。 |
    | `display_name` | `str` | 否 | `""` | 展示文件名。不传时默认使用 `image`。 |
    | `image_size` | `tuple[int, int]` | 否 | `None` | 图片的宽和高（像素），两者都必须大于零。省略时从上传内容读取并缓存，复用 `file_key` 无需再次下载图片。 |

=== "异常"

    | 场景 | 异常 |
    | --- | --- |
    | `payload` 为空或图片宽高小于等于零 | `ValueError` |
    | 上传 ticket 响应格式不符合预期 | `OopzApiError` |
    | 文件 PUT 上传失败 | `OopzApiError` |

---

## 与消息发送配合

如果你只是想发送图片，通常不需要手动调用 `upload_file()`。

推荐使用 `Image` 配合 `send_message()`，SDK 会在发送前自动上传图片。`Image` 的输入类型和 `upload_file()` 的 `file` 参数一致。

```python
from oopz_sdk.models.segment import Image

await bot.messages.send_message(
    Image("./demo.png"),
    area=area,
    channel=channel,
)
```

=== "自动上传流程"

    发送尚未上传的本地图片时，`send_message()` 会自动上传图片并组装消息。

    1. 读取图片内容、宽高和文件大小。
    2. 调用 `bot.media.upload_bytes(...)` 上传图片。
    3. 根据上传结果创建新的 `Image` Segment。
    4. 生成 Oopz 图片占位文本：

        ```text
        ![IMAGEw{width}h{height}]({file_key})
        ```

    5. 生成图片附件信息。
    6. 发送最终消息。

=== "Image Segment 字段"

    对应模型：`oopz_sdk.models.segment.Image`

    | 字段 / 属性 | 类型 | 默认值 | 说明 |
    | --- | --- | --- | --- |
    | `file` | `ImageInput \| None` | `None` | 待上传图片输入。支持路径、bytes、base64、data URL 和 file-like。 |
    | `file_key` | `str` | `""` | 已上传文件 key。 |
    | `url` | `str` | `""` | 已上传文件 URL。 |
    | `width` | `int` | `0` | 图片宽度。 |
    | `height` | `int` | `0` | 图片高度。 |
    | `file_size` | `int` | `0` | 文件大小，单位为 bytes。 |
    | `hash` | `str` | `""` | 文件 hash。 |
    | `animated` | `bool` | `False` | 是否为动画图片。 |
    | `display_name` | `str` | `""` | 展示文件名。 |
    | `preview_file_key` | `str` | `""` | 预览文件 key。 |
    | `is_uploaded` | `bool` | - | 是否已经有 `file_key` 和 `url`。 |
    | `has_file` | `bool` | - | 是否带有待上传图片输入。 |
    | `can_send` | `bool` | - | 有本地文件或同时有 `file_key` 和 `url` 时为 `True`。该属性不查缓存也不下载图片，只传 `file_key` 或只传 `url` 时返回 `False`。 |

    `Image(file_path=...)` 仍可作为旧参数兼容写法使用，但实例属性统一是 `file`，不再提供 `file_path`、`local_path`、`source_path` 或 `has_local_file`。

=== "手动上传后复用"

    如果你希望先上传图片，再多次复用上传结果，可以手动调用 `upload_file()`，再创建 `Image.from_uploaded()`。

    ```python
    from oopz_sdk.models.segment import Image

    uploaded = await bot.media.upload_file(
        file="./demo.png",
        file_type="IMAGE",
        ext="png",
    )

    image = Image.from_uploaded(
        file_key=uploaded.file_key,
        url=uploaded.url,
        width=640,
        height=360,
        file_size=uploaded.file_size,
        animated=uploaded.animated,
        display_name=uploaded.display_name,
    )

    await bot.messages.send_message(
        image,
        area=area,
        channel=channel,
    )
    ```
---

## 与附件模型的关系

`upload_file()` 返回的是 `UploadedFileResult`，它表示“上传结果”。

真正发送图片消息时，SDK 会进一步把图片 Segment 转换成 `ImageAttachment`。

```python
attachment = image.to_attachment()
```

=== "ImageAttachment 字段"

    对应模型：`oopz_sdk.models.ImageAttachment`

    | 字段 | 类型 | 默认值 | 说明 |
    | --- | --- | --- | --- |
    | `file_key` | `str` | `""` | 文件 key。 |
    | `url` | `str` | `""` | 文件 URL。 |
    | `attachment_type` | `str` | `""` | 附件类型。图片附件为 `IMAGE`。 |
    | `display_name` | `str` | `""` | 展示文件名。 |
    | `file_size` | `int` | `0` | 文件大小，单位为 bytes。 |
    | `animated` | `bool` | `False` | 是否为动画图片。 |
    | `hash` | `str` | `""` | 文件 hash。 |
    | `width` | `int` | `0` | 图片宽度。 |
    | `height` | `int` | `0` | 图片高度。 |
    | `preview_file_key` | `str` | `""` | 预览文件 key。 |

=== "注意事项"

    `Attachment.parse(payload)` 会按 `attachmentType` 自动派发：

    | `attachmentType` | 解析为 |
    | --- | --- |
    | `IMAGE` | `ImageAttachment` |
    | `AUDIO` | `AudioAttachment` |
    | `FILE` | `FileAttachment` |
    | 其他 / 缺失 | 抛 `OopzApiError` |

    服务端推送的消息 attachments 字段会通过 `Attachment.parse` 解析；用户侧手动构造时建议使用对应子类的 `from_manually(...)`。
