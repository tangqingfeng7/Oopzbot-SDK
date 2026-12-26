"""用真实浏览器登录 Oopz 网页端，提取 SDK 需要的凭据（含签名私钥）。

账号密码登录失效时用它兜底。先安装 SDK，再运行：

    python credential_tool.py

默认打印可直接设置的环境变量，之后用 ``OopzConfig.from_env()`` 创建配置。
"""

import argparse
import asyncio
import json
import os
import sys

from oopz_sdk import OopzLoginCredentials, save_credentials_json
from oopz_sdk.auth.password_login import _bash_env_lines, _powershell_env_lines
from oopz_sdk.utils.jwt import jwt_expired

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
BROWSER_DATA_DIR = os.path.join(PROJECT_ROOT, ".oopz_capture_credentials")
OOPZ_WEB_URL = "https://web.oopz.cn"

LOGIN_TIMEOUT_SECONDS = 300
WS_EVENT_AUTH = 253


def ensure_playwright():
    """确保 playwright 和 chromium 已安装"""
    try:
        from playwright.async_api import async_playwright  # noqa: F401
        return True
    except ImportError:
        print("[!] playwright 未安装，正在安装...")
        code1 = os.system(f'"{sys.executable}" -m pip install playwright')
        code2 = os.system(f'"{sys.executable}" -m playwright install chromium')
        print()
        if code1 != 0 or code2 != 0:
            print("[x] playwright 或 chromium 安装失败，请手动安装后重试。")
            return False
        try:
            from playwright.async_api import async_playwright  # noqa: F401
            return True
        except ImportError:
            print("[x] playwright 安装后仍不可用，请检查 Python 环境。")
            return False


# ---------------------------------------------------------------------------
# 页面加载前注入脚本：拦截 Web Crypto API，强制私钥可导出
# ---------------------------------------------------------------------------
# Oopz 网页端可能使用 Web Crypto API 生成/导入 RSA 密钥，
# 默认 extractable=false 导致无法从 IndexedDB 直接导出。
# 此脚本在页面加载前覆写 SubtleCrypto 原型方法，
# 将所有签名用途的密钥强制设为 extractable=true，
# 并在密钥生成/导入/首次签名时自动导出为 PKCS#8 PEM。
# ---------------------------------------------------------------------------

JS_CRYPTO_HOOK = """
(() => {
    window.__oopz_captured_pem = null;
    window.__oopz_key_events = [];

    const _subtle = crypto.subtle;
    const _importKey   = _subtle.importKey.bind(_subtle);
    const _generateKey = _subtle.generateKey.bind(_subtle);
    const _sign        = _subtle.sign.bind(_subtle);
    const _exportKey   = _subtle.exportKey.bind(_subtle);

    async function exportAsPem(key) {
        try {
            const ab    = await _exportKey('pkcs8', key);
            const bytes = new Uint8Array(ab);
            let bin = '';
            for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
            const b64   = btoa(bin);
            const lines = b64.match(/.{1,64}/g) || [];
            return '-----BEGIN PRIVATE KEY-----\\n' + lines.join('\\n') + '\\n-----END PRIVATE KEY-----';
        } catch (e) {
            window.__oopz_key_events.push({action: 'export_failed', error: e.message});
            return null;
        }
    }

    crypto.subtle.importKey = async function(format, keyData, algorithm, extractable, keyUsages) {
        const isSignKey = keyUsages && (keyUsages.includes('sign'));
        if (isSignKey) extractable = true;

        const key = await _importKey(format, keyData, algorithm, extractable, keyUsages);

        if (key && key.type === 'private') {
            window.__oopz_key_events.push({action: 'importKey', format, extractable: key.extractable});
            if (!window.__oopz_captured_pem && key.extractable) {
                window.__oopz_captured_pem = await exportAsPem(key);
            }
        }
        return key;
    };

    crypto.subtle.generateKey = async function(algorithm, extractable, keyUsages) {
        const isSignKey = keyUsages && (keyUsages.includes('sign'));
        if (isSignKey) extractable = true;

        const result = await _generateKey(algorithm, extractable, keyUsages);
        const pk = result && result.privateKey ? result.privateKey
                 : (result && result.type === 'private') ? result : null;

        if (pk) {
            window.__oopz_key_events.push({action: 'generateKey', extractable: pk.extractable});
            if (!window.__oopz_captured_pem && pk.extractable) {
                window.__oopz_captured_pem = await exportAsPem(pk);
            }
        }
        return result;
    };

    crypto.subtle.sign = async function(algorithm, key, data) {
        if (key && key.type === 'private' && !window.__oopz_captured_pem) {
            window.__oopz_key_events.push({action: 'sign', extractable: key.extractable});
            if (key.extractable) {
                window.__oopz_captured_pem = await exportAsPem(key);
            }
        }
        return _sign(algorithm, key, data);
    };
})();
"""

# ---------------------------------------------------------------------------
# 从 IndexedDB / localStorage 搜索 RSA 私钥（全量扫描）
# ---------------------------------------------------------------------------

JS_SCAN_STORAGE = """
async () => {
    const results = [];

    // ---- IndexedDB ----
    let databases = [];
    try { databases = await indexedDB.databases(); } catch(e) {}

    for (const dbInfo of databases) {
        try {
            const db = await new Promise((resolve, reject) => {
                const req = indexedDB.open(dbInfo.name);
                req.onsuccess = () => resolve(req.result);
                req.onerror = () => reject(req.error);
            });

            for (const storeName of db.objectStoreNames) {
                try {
                    const tx    = db.transaction(storeName, 'readonly');
                    const store = tx.objectStore(storeName);
                    const keys  = await new Promise((r, j) => {
                        const q = store.getAllKeys(); q.onsuccess = () => r(q.result); q.onerror = () => j(q.error);
                    });
                    const items = await new Promise((r, j) => {
                        const q = store.getAll(); q.onsuccess = () => r(q.result); q.onerror = () => j(q.error);
                    });

                    for (let i = 0; i < items.length; i++) {
                        const item = items[i];
                        const key  = keys[i];
                        const loc  = {db: dbInfo.name, store: storeName, key: String(key)};

                        if (!item) continue;

                        // --- CryptoKey / CryptoKeyPair ---
                        const pk = (item.privateKey instanceof CryptoKey) ? item.privateKey
                                 : (item instanceof CryptoKey && item.type === 'private') ? item
                                 : null;
                        if (pk) {
                            if (pk.extractable) {
                                try {
                                    const ab    = await crypto.subtle.exportKey('pkcs8', pk);
                                    const bytes = new Uint8Array(ab);
                                    let bin = '';
                                    for (let j = 0; j < bytes.length; j++) bin += String.fromCharCode(bytes[j]);
                                    const b64   = btoa(bin);
                                    const lines = b64.match(/.{1,64}/g) || [];
                                    const pem   = '-----BEGIN PRIVATE KEY-----\\n' + lines.join('\\n') + '\\n-----END PRIVATE KEY-----';
                                    results.push({type: 'CryptoKey-PKCS8', pem, ...loc});
                                } catch(e) {
                                    results.push({type: 'CryptoKey-ExportError', error: e.message, ...loc});
                                }
                            } else {
                                results.push({
                                    type: 'CryptoKey-NonExportable',
                                    algorithm: pk.algorithm ? pk.algorithm.name : 'unknown',
                                    usages: Array.from(pk.usages || []),
                                    ...loc
                                });
                            }
                            continue;
                        }

                        // --- PEM 明文字符串 ---
                        const str = typeof item === 'string' ? item : JSON.stringify(item || '');
                        if (str.includes('PRIVATE KEY')) {
                            const m = str.match(/-----BEGIN[\\s\\S]*?PRIVATE KEY-----[\\s\\S]*?-----END[\\s\\S]*?PRIVATE KEY-----/);
                            if (m) {
                                results.push({type: 'PEM-String', pem: m[0].replace(/\\\\n/g, '\\n'), ...loc});
                            }
                        }

                        // --- JWK 格式 ---
                        if (typeof item === 'object' && item.kty === 'RSA' && item.d) {
                            results.push({type: 'JWK', jwk: JSON.stringify(item), ...loc});
                        }

                        // --- 深层嵌套: 对象中可能包含 d/n/e 等 RSA 分量 ---
                        if (typeof item === 'object' && !Array.isArray(item)) {
                            for (const [vk, vv] of Object.entries(item)) {
                                if (vv && typeof vv === 'object' && vv.kty === 'RSA' && vv.d) {
                                    results.push({type: 'Nested-JWK', jwk: JSON.stringify(vv), field: vk, ...loc});
                                }
                                if (vv instanceof CryptoKey && vv.type === 'private') {
                                    if (vv.extractable) {
                                        try {
                                            const ab2 = await crypto.subtle.exportKey('pkcs8', vv);
                                            const b2  = new Uint8Array(ab2);
                                            let bin2 = '';
                                            for (let j = 0; j < b2.length; j++) bin2 += String.fromCharCode(b2[j]);
                                            const b642 = btoa(bin2);
                                            const l2   = b642.match(/.{1,64}/g) || [];
                                            const p2   = '-----BEGIN PRIVATE KEY-----\\n' + l2.join('\\n') + '\\n-----END PRIVATE KEY-----';
                                            results.push({type: 'Nested-CryptoKey', pem: p2, field: vk, ...loc});
                                        } catch(e) {}
                                    } else {
                                        results.push({type: 'Nested-CryptoKey-NonExportable', field: vk, ...loc});
                                    }
                                }
                            }
                        }
                    }
                } catch(e) {}
            }
            db.close();
        } catch(e) {}
    }

    // ---- localStorage + sessionStorage ----
    for (const storage of [localStorage, sessionStorage]) {
        const sName = storage === localStorage ? 'localStorage' : 'sessionStorage';
        for (let i = 0; i < storage.length; i++) {
            const lsKey = storage.key(i);
            const val   = storage.getItem(lsKey) || '';
            if (val.includes('PRIVATE KEY')) {
                const m = val.match(/-----BEGIN[\\s\\S]*?PRIVATE KEY-----[\\s\\S]*?-----END[\\s\\S]*?PRIVATE KEY-----/);
                if (m) results.push({type: sName + '-PEM', pem: m[0], key: lsKey});
            }
            try {
                const obj = JSON.parse(val);
                if (obj && obj.kty === 'RSA' && obj.d) {
                    results.push({type: sName + '-JWK', jwk: val, key: lsKey});
                }
            } catch(e) {}
        }
    }

    return results;
}
"""

# ---------------------------------------------------------------------------
# 获取注入钩子捕获的密钥 + 密钥事件日志
# ---------------------------------------------------------------------------

JS_GET_CAPTURED = """
() => ({
    pem: window.__oopz_captured_pem || null,
    events: window.__oopz_key_events || [],
})
"""


# ---------------------------------------------------------------------------
# JWK → PEM 转换
# ---------------------------------------------------------------------------

def jwk_to_pem(jwk_data):
    """将 JWK 格式的 RSA 私钥转换为 PEM"""
    try:
        from cryptography.hazmat.primitives.asymmetric.rsa import (
            RSAPrivateNumbers, RSAPublicNumbers,
            rsa_crt_dmp1, rsa_crt_dmq1, rsa_crt_iqmp,
        )
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.backends import default_backend
        import base64

        jwk = json.loads(jwk_data) if isinstance(jwk_data, str) else jwk_data

        def b64url_to_int(data):
            data += "=" * (4 - len(data) % 4)
            return int.from_bytes(base64.urlsafe_b64decode(data), "big")

        n, e = b64url_to_int(jwk["n"]), b64url_to_int(jwk["e"])
        d    = b64url_to_int(jwk["d"])
        p, q = b64url_to_int(jwk["p"]), b64url_to_int(jwk["q"])
        dp = b64url_to_int(jwk["dp"]) if "dp" in jwk else rsa_crt_dmp1(d, p)
        dq = b64url_to_int(jwk["dq"]) if "dq" in jwk else rsa_crt_dmq1(d, q)
        qi = b64url_to_int(jwk["qi"]) if "qi" in jwk else rsa_crt_iqmp(p, q)

        private_key = RSAPrivateNumbers(
            p, q, d, dp, dq, qi, RSAPublicNumbers(e, n),
        ).private_key(default_backend())

        return private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
    except Exception as exc:
        print(f"  [!] JWK → PEM 转换失败: {exc}")
        return None


# ---------------------------------------------------------------------------
# 核心：浏览器捕获
# ---------------------------------------------------------------------------

async def capture_credentials() -> OopzLoginCredentials | None:
    """打开浏览器等待用户登录，返回捕获到的凭据；没有登录时返回 None。"""
    from playwright.async_api import async_playwright

    captured: dict[str, str] = {}
    finished = asyncio.Event()
    expired_warned = False

    def accept(person_uid, device_id, token, app_version="") -> None:
        # 各项必须来自同一个请求，否则换账号登录时会把旧 UID 和新 token 拼在一起。
        nonlocal expired_warned
        if captured or not (person_uid and device_id and token):
            return
        if jwt_expired(token):
            if not expired_warned:
                expired_warned = True
                print("  [!] 浏览器里的登录已过期，请重新登录")
            return
        captured.update(
            person_uid=person_uid, device_id=device_id, jwt_token=token, app_version=app_version or ""
        )
        print(f"  [+] 已捕获登录凭据，用户 UID: {person_uid}")
        finished.set()

    def on_request(request) -> None:
        headers = request.headers
        accept(
            headers.get("oopz-person"),
            headers.get("oopz-device-id"),
            headers.get("oopz-signature"),
            headers.get("oopz-app-version-number"),
        )

    def on_frame(payload) -> None:
        try:
            data = json.loads(payload)
            if data.get("event") != WS_EVENT_AUTH:
                return
            body = data.get("body") or {}
            if isinstance(body, str):
                body = json.loads(body)
            accept(body.get("person"), body.get("deviceId"), body.get("signature"))
        except (AttributeError, TypeError, ValueError):
            pass

    print("即将打开浏览器，请在 Oopz 网页端登录。之前登录过的账号会自动捕获。")
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=BROWSER_DATA_DIR,
            headless=False,
            viewport={"width": 1280, "height": 800},
            locale="zh-CN",
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            # 窗口被关掉时不用等到超时。
            context.on("close", lambda _: finished.set())
            page = context.pages[0] if context.pages else await context.new_page()
            await page.add_init_script(JS_CRYPTO_HOOK)
            page.on("request", on_request)
            page.on("websocket", lambda ws: ws.on("framesent", on_frame))
            await page.goto(OOPZ_WEB_URL, wait_until="domcontentloaded")

            try:
                await asyncio.wait_for(finished.wait(), timeout=LOGIN_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                pass
            if not captured:
                return None

            # 页面首次签名时钩子才能拿到私钥。
            await asyncio.sleep(3)
            private_key = None
            try:
                private_key = await _try_extract_key(page) or await _retry_with_clear(page)
            except Exception as exc:
                print(f"  [!] 提取私钥失败: {exc}")
        finally:
            await context.close()

    return OopzLoginCredentials(private_key_pem=private_key or "", **captured)


async def _try_extract_key(page) -> str | None:
    """尝试从注入钩子和存储扫描中提取 RSA 私钥"""

    # 策略 1：从注入钩子的全局变量获取（importKey/generateKey/sign 时自动捕获）
    try:
        captured = await page.evaluate(JS_GET_CAPTURED)
        events = captured.get("events", [])
        if events:
            print(f"  [i] 密钥操作日志 ({len(events)} 条):")
            for ev in events:
                print(f"      {ev}")

        pem = captured.get("pem")
        if pem:
            print(f"  [+] RSA 私钥:  已通过 Crypto API 钩子捕获")
            return pem
    except Exception as exc:
        print(f"  [!] 读取钩子数据失败: {exc}")

    # 策略 2：全量扫描 IndexedDB / localStorage / sessionStorage
    print("  [i] 钩子未捕获密钥，尝试扫描浏览器存储...")
    try:
        scan_results = await page.evaluate(JS_SCAN_STORAGE)
        if scan_results:
            print(f"  [i] 存储扫描发现 {len(scan_results)} 条密钥相关数据:")
            for item in scan_results:
                loc = f"{item.get('db', item.get('key', '?'))}/{item.get('store', '')}"
                print(f"      类型={item['type']}  位置={loc}")

            for item in scan_results:
                pem = item.get("pem")
                if pem:
                    pem = pem.replace("\\n", "\n")
                    print(f"  [+] RSA 私钥:  已从 {item['type']} 提取")
                    return pem

                jwk = item.get("jwk")
                if jwk:
                    pem = jwk_to_pem(jwk)
                    if pem:
                        print(f"  [+] RSA 私钥:  已从 JWK 转换为 PEM")
                        return pem
        else:
            print("  [i] 存储扫描未发现任何密钥数据")
    except Exception as exc:
        print(f"  [!] 存储扫描出错: {exc}")

    return None


async def _retry_with_clear(page) -> str | None:
    """
    清除 IndexedDB 中的 CryptoKey 缓存后刷新页面，
    迫使 Oopz 网页端重新 import/generate 密钥，
    此时注入的钩子可以强制 extractable=true 并捕获。
    """
    print()
    print("  密钥可能以不可导出的 CryptoKey 形式缓存在 IndexedDB 中。")
    print("  需要清除缓存并刷新页面，让钩子在密钥重新生成时拦截。")
    print("  （不会影响登录状态，密钥会自动重新生成并注册）")
    print()
    choice = input("  输入 y 清除密钥缓存并刷新，其他键跳过: ").strip().lower()
    if choice != "y":
        return None

    print("\n  正在清除 IndexedDB 密钥缓存...")

    # 删除所有 IndexedDB 数据库（保留 cookie/localStorage 以维持登录）
    try:
        deleted = await page.evaluate("""
            async () => {
                const deleted = [];
                try {
                    const dbs = await indexedDB.databases();
                    for (const db of dbs) {
                        try {
                            await new Promise((resolve, reject) => {
                                const req = indexedDB.deleteDatabase(db.name);
                                req.onsuccess = () => resolve();
                                req.onerror = () => reject(req.error);
                                req.onblocked = () => resolve();
                            });
                            deleted.push(db.name);
                        } catch(e) {}
                    }
                } catch(e) {}
                return deleted;
            }
        """)
        if deleted:
            print(f"  [i] 已删除 {len(deleted)} 个 IndexedDB 数据库: {', '.join(deleted)}")
        else:
            print("  [i] 没有找到可删除的 IndexedDB 数据库")
    except Exception as exc:
        print(f"  [!] 清除失败: {exc}")

    # 刷新页面（init_script 会自动重新注入）
    print("  正在刷新页面...")
    await page.reload(wait_until="domcontentloaded")
    print("  页面已刷新，等待密钥重新生成...\n")

    # 等待 Oopz 客户端完成初始化和首次 API 调用
    for i in range(15):
        await asyncio.sleep(2)
        try:
            captured = await page.evaluate(JS_GET_CAPTURED)
            pem = captured.get("pem")
            if pem:
                print(f"  [+] RSA 私钥:  刷新后通过钩子成功捕获！")
                return pem
            events = captured.get("events", [])
            if events and i % 3 == 0:
                print(f"  [i] 等待中... 已记录 {len(events)} 条密钥操作")
        except Exception:
            pass

    print("  [!] 刷新后仍未捕获到密钥")
    return None


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用浏览器登录 Oopz 并提取 SDK 凭据")
    parser.add_argument("--print-env", choices=("powershell", "bash"), help="打印可直接设置的环境变量")
    parser.add_argument("--output", help="保存凭据 JSON 的路径；文件含真实 token 和私钥")
    args = parser.parse_args(argv)
    if not args.print_env and not args.output:
        args.print_env = "powershell" if os.name == "nt" else "bash"

    if not ensure_playwright():
        return 1
    credentials = asyncio.run(capture_credentials())
    if credentials is None:
        print("没有捕获到登录凭据，请重新运行并完成登录。")
        return 1

    print(json.dumps(credentials.masked(), ensure_ascii=False, indent=2))
    if not credentials.private_key_pem:
        print("[!] 没有获取到签名私钥。SDK 会改用内置私钥，如果官方已更换密钥，这组凭据将无法使用。")
    if args.output:
        print(f"已保存凭据 JSON: {save_credentials_json(credentials, args.output)}")
    # 环境里可能还留着手机号密码，要指明只用这组凭据。
    if args.print_env == "powershell":
        print("$env:OOPZ_LOGIN_METHOD = 'credentials'")
        print(_powershell_env_lines(credentials))
    elif args.print_env == "bash":
        print("export OOPZ_LOGIN_METHOD=credentials")
        print(_bash_env_lines(credentials))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
