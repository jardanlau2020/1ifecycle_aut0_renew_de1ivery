#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ACLClouds 面板取证（只读）—— 为「Temps restant 读不到」找数据来源。

2026-11-21：新面板把「Temps restant」文案拿掉了（run 44902796488 实证，页面只剩
Accueil / Apps Web / Domaines / Bare metal / Business / Réseau / Console 这套导航）。
本脚本**只取证、不点任何按钮、不改续期逻辑**，产出三样：

    server_page.html   服务器页完整 DOM（driver.page_source）
    xhr_dump.json      加载期间所有 XHR/fetch 的 URL、状态、content-type、body 前 4000 字
    elements.json      页面里所有可能表示剩余时间的元素（文本 + tag + class）

环境变量：ACLCLOUDS_SESSION_COOKIE（必填）、ACLCLOUDS_SERVER_ID、ACLCLOUDS_BASE_URL
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

COOKIE = (os.environ.get("ACLCLOUDS_SESSION_COOKIE") or "").strip()
SERVER_ID = (os.environ.get("ACLCLOUDS_SERVER_ID") or "f743cf50").strip()
BASE_URL = (os.environ.get("ACLCLOUDS_BASE_URL") or "https://aclclouds.com").rstrip("/")
COOKIE_NAME = "__Host-aclclouds_session"
WAIT = float(os.environ.get("PROBE_WAIT") or "8")

# 任何「N j」「N jour(s)」「N day(s)」「N hours」都算候选
_REMAIN_HINT = re.compile(r"\d+\s*(?:j(?:our)?s?|d(?:ay)?s?|h(?:eure)?s?|hours?)\b", re.I)


def log(msg: str) -> None:
    print(msg, flush=True)


def build_driver():
    from selenium import webdriver
    from selenium.webdriver.chromium.options import ChromiumOptions

    opts = ChromiumOptions()
    opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--window-size=1920,1080")
    # performance 日志 = 拿 Network.responseReceived 事件的唯一稳定途径
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    return webdriver.Chrome(options=opts)


def collect_xhr(driver):
    """从 performance 日志取所有响应，再逐个 getResponseBody。"""
    entries = []
    try:
        raw = driver.get_log("performance")
    except Exception as exc:
        log(f"  ⚠️ 读 performance 日志失败: {type(exc).__name__}: {exc}")
        return entries
    for item in raw:
        try:
            msg = json.loads(item["message"])["message"]
        except Exception:
            continue
        if msg.get("method") != "Network.responseReceived":
            continue
        p = msg.get("params", {})
        resp = p.get("response", {}) or {}
        url = resp.get("url", "")
        if not url or url.startswith("data:"):
            continue
        entries.append({
            "request_id": p.get("requestId"),
            "url": url,
            "status": resp.get("status"),
            "mime": resp.get("mimeType"),
            "type": p.get("type"),
        })
    # 只对「可能是数据」的响应取 body，避免把图片/字体全拖下来
    keep = ("json", "text", "javascript", "plain")
    out = []
    for e in entries:
        mime = (e.get("mime") or "").lower()
        body = ""
        if any(k in mime for k in keep) or "/api/" in e["url"]:
            try:
                body = driver.execute_cdp_cmd("Network.getResponseBody",
                                              {"requestId": e["request_id"]}).get("body", "")
            except Exception as exc:
                body = f"<getResponseBody 失败: {type(exc).__name__}>"
        out.append({k: e[k] for k in ("url", "status", "mime", "type")} | {"body": body[:20000]})
    return out


def collect_elements(driver):
    """页面上所有像「剩余时间」的元素。"""
    js = r"""
    var out = [];
    var re = /(\d+\s*(?:j(?:our)?s?|d(?:ay)?s?|h(?:eure)?s?|hours?)\b)|(restant)|(remaining)|(expire)/i;
    var all = document.querySelectorAll('body *');
    for (var i = 0; i < all.length; i++) {
      var el = all[i];
      if (el.children.length > 3) continue;
      var t = (el.innerText || el.textContent || '').trim();
      if (!t || t.length > 160) continue;
      if (!re.test(t)) continue;
      out.push({tag: el.tagName, cls: String(el.className || '').slice(0, 120),
                id: el.id || '', text: t.slice(0, 160)});
      if (out.length >= 60) break;
    }
    return JSON.stringify(out);
    """
    try:
        raw = driver.execute_script(js)
        return json.loads(raw or "[]")
    except Exception as exc:
        log(f"  ⚠️ 取元素失败: {type(exc).__name__}: {exc}")
        return []


def collect_buttons(driver):
    """续期按钮 / 确认弹窗候选文案，供第二步核对选择器。"""
    js = r"""
    var out = [];
    var bs = document.querySelectorAll('button, a, [role=button]');
    for (var i = 0; i < bs.length; i++) {
      var b = bs[i];
      var t = (b.innerText || b.textContent || '').trim();
      if (!t || t.length > 60) continue;
      out.push({tag: b.tagName, text: t, cls: String(b.className || '').slice(0, 120),
                id: b.id || '', disabled: !!b.disabled,
                href: (b.getAttribute && b.getAttribute('href')) || ''});
      if (out.length >= 80) break;
    }
    return JSON.stringify(out);
    """
    try:
        return json.loads(driver.execute_script(js) or "[]")
    except Exception as exc:
        log(f"  ⚠️ 取按钮失败: {type(exc).__name__}: {exc}")
        return []


def main() -> int:
    if not COOKIE:
        log("❌ 缺 ACLCLOUDS_SESSION_COOKIE")
        return 2

    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait

    driver = build_driver()
    try:
        driver.execute_cdp_cmd("Network.enable", {})
        driver.get(BASE_URL)
        time.sleep(3)
        driver.execute_cdp_cmd("Network.setCookie", {
            "name": COOKIE_NAME, "value": COOKIE, "domain": "aclclouds.com",
            "path": "/", "secure": True, "httpOnly": True, "sameSite": "Lax",
        })
        url = f"{BASE_URL}/server/{SERVER_ID}"
        log(f"🚀 取证: {url}")
        driver.get(url)
        try:
            WebDriverWait(driver, 25).until(
                lambda d: d.find_element(By.TAG_NAME, "body").text.strip())
        except Exception as exc:
            log(f"  ⚠️ 等正文超时: {type(exc).__name__}")
        time.sleep(WAIT)                      # 给 SPA 的 XHR 留时间

        log(f"  最终 URL: {driver.current_url}")
        html = driver.page_source or ""
        with open("server_page.html", "w", encoding="utf-8") as fh:
            fh.write(html)
        log(f"  server_page.html: {len(html)} chars")

        xhr = collect_xhr(driver)
        with open("xhr_dump.json", "w", encoding="utf-8") as fh:
            json.dump(xhr, fh, ensure_ascii=False, indent=2)
        log(f"  xhr_dump.json: {len(xhr)} 条响应")

        api_like = [x for x in xhr if "/api/" in x["url"] or "json" in (x["mime"] or "").lower()]
        log("  ── 疑似数据接口 ──")
        for x in api_like[:40]:
            hit = "★" if _REMAIN_HINT.search(x["body"] or "") else " "
            log(f"  {hit} {x['status']} {x['mime']} {x['url'][:150]}")

        els = collect_elements(driver)
        with open("elements.json", "w", encoding="utf-8") as fh:
            json.dump({"elements": els, "buttons": collect_buttons(driver)},
                      fh, ensure_ascii=False, indent=2)
        log(f"  elements.json: {len(els)} 个候选元素")
        for e in els[:25]:
            log(f"    <{e['tag']} class='{e['cls'][:40]}'> {e['text'][:80]}")

        log("  ── 命中剩余时间的接口 ──")
        for x in api_like:
            if _REMAIN_HINT.search(x["body"] or ""):
                log(f"  ★ {x['url'][:150]}")
                log(f"    {x['body'][:600]}")

        log("  ── 页面正文前 500 字 ──")
        try:
            log("  " + driver.find_element(By.TAG_NAME, "body").text[:500].replace("\n", " | "))
        except Exception:
            pass

        # 2026-11-21 补：直接打面板自己的 JSON 接口，拿完整（不被截断的）数据。
        # run 44903265580 已证实 /api/client 能列出账号下的服务器，
        # 而配置里的 SERVER_ID 打开 /server/<id> 后 /api/client/servers/<id> 是 404。
        driver.set_script_timeout(40)
        api_out = {}
        for ep in ("/api/client", f"/api/client/servers/{SERVER_ID}",
                   f"/api/client/servers/{SERVER_ID}/resources"):
            js = ("var cb=arguments[0];"
                  "fetch(arguments[1],{credentials:'include',headers:{'Accept':'application/json'}})"
                  ".then(function(r){return r.text().then(function(t){cb({s:r.status,t:t});});})"
                  ".catch(function(e){cb({s:-1,t:String(e)});});")
            try:
                res = driver.execute_async_script(js, ep)
                api_out[ep] = res
                log(f"  [api] {ep} -> {res.get('s')} ({len(res.get('t') or '')} chars)")
            except Exception as exc:
                api_out[ep] = {"s": -2, "t": f"{type(exc).__name__}: {exc}"}
                log(f"  [api] {ep} 失败: {type(exc).__name__}")
        with open("api_dump.json", "w", encoding="utf-8") as fh:
            json.dump(api_out, fh, ensure_ascii=False, indent=2)
        return 0
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
