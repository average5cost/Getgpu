"""Dynamic Tampermonkey userscript generator for one-click & auto Token sync."""

from __future__ import annotations

import json


def render_userscript(server_url: str, sync_key: str) -> str:
    clean_url = server_url.rstrip("/")
    js_url = json.dumps(clean_url)
    js_key = json.dumps(sync_key)
    return f"""// ==UserScript==
// @name         GetGPU · AutoDL Token 一键同步助手
// @namespace    https://github.com/getgpu/autodl-sync
// @version      1.1.0
// @description  自动捕获当前 AutoDL 子账号/个人账号 Authorization Token 并同步到 GetGPU
// @match        https://*.autodl.com/*
// @match        https://autodl.com/*
// @match        https://*.autodl.art/*
// @match        https://autodl.art/*
// @run-at       document-start
// @grant        unsafeWindow
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @connect      127.0.0.1
// @connect      localhost
// @connect      *
// ==/UserScript==

(function () {{
  "use strict";
  const DEFAULT_SERVER = {js_url};
  const DEFAULT_KEY = {js_key};
  let capturedToken = "";
  let lastSyncedToken = "";
  let btn = null;

  const getServer = () => (GM_getValue("getgpu_server", DEFAULT_SERVER) || DEFAULT_SERVER).replace(/\\/+$/, "");
  const getKey = () => GM_getValue("getgpu_key", DEFAULT_KEY) || DEFAULT_KEY;

  function extractJwt(val) {{
    if (typeof val !== "string") return "";
    const m = val.match(/eyJ[A-Za-z0-9_-]{{10,}}\\.[A-Za-z0-9_-]{{10,}}\\.[A-Za-z0-9_-]{{10,}}/);
    return m ? m[0] : "";
  }}

  function recordToken(val, autoSync) {{
    const clean = extractJwt(val);
    if (!clean) return;
    if (clean === capturedToken) return;
    capturedToken = clean;
    if (autoSync && clean !== lastSyncedToken) syncToken(false);
  }}

  function scanStorage() {{
    const pageWin = typeof unsafeWindow !== "undefined" ? unsafeWindow : window;
    for (const store of [pageWin.localStorage, pageWin.sessionStorage]) {{
      try {{
        for (let i = 0; i < store.length; i++) {{
          const found = extractJwt(store.getItem(store.key(i)) || "");
          if (found) {{ recordToken(found, false); return found; }}
        }}
      }} catch (_) {{}}
    }}
    return capturedToken;
  }}

  const pageWin = typeof unsafeWindow !== "undefined" ? unsafeWindow : window;
  const origSetHeader = pageWin.XMLHttpRequest.prototype.setRequestHeader;
  pageWin.XMLHttpRequest.prototype.setRequestHeader = function (name, value) {{
    if (String(name).toLowerCase() === "authorization") recordToken(String(value), true);
    return origSetHeader.apply(this, arguments);
  }};

  const origFetch = pageWin.fetch;
  if (typeof origFetch === "function") {{
    pageWin.fetch = function (input, init) {{
      try {{
        const h = init && init.headers;
        if (h && typeof h.get === "function") recordToken(h.get("authorization") || "", true);
        else if (h && typeof h === "object") {{
          for (const k of Object.keys(h)) {{
            if (k.toLowerCase() === "authorization") recordToken(String(h[k]), true);
          }}
        }}
      }} catch (_) {{}}
      return origFetch.apply(this, arguments);
    }};
  }}

  function setBtn(text, bg) {{
    if (!btn) return;
    btn.textContent = text;
    if (bg) btn.style.background = bg;
  }}

  function syncToken(manual) {{
    const token = capturedToken || scanStorage();
    if (!token) {{
      if (manual) alert("尚未捕获到 Token，请先在 AutoDL 控制台点击任意菜单（如算力市场/容器实例）后再点同步。");
      return;
    }}
    setBtn("GetGPU 同步中...", "#1d4ed8");
    GM_xmlhttpRequest({{
      method: "POST",
      url: getServer() + "/api/token/sync",
      headers: {{ "Content-Type": "application/json", "X-Sync-Key": getKey() }},
      data: JSON.stringify({{ token: token, switch_to_web: true }}),
      onload: function (res) {{
        try {{
          const data = JSON.parse(res.responseText || "{{}}");
          if (res.status >= 200 && res.status < 300 && data.ok) {{
            lastSyncedToken = token;
            const tip = (data.token_info && data.token_info.label) || "同步成功";
            setBtn("GetGPU ✓ " + tip, "#15803d");
            if (manual) alert("同步成功！\\n" + data.message + "\\n" + tip);
          }} else {{
            setBtn("GetGPU 同步失败", "#b91c1c");
            if (manual) alert("同步失败：" + (data.detail || data.message || ("HTTP " + res.status)));
          }}
        }} catch (e) {{
          setBtn("GetGPU 响应异常", "#b91c1c");
          if (manual) alert("解析响应失败：" + e);
        }}
      }},
      onerror: function () {{
        setBtn("GetGPU 未启动", "#92400e");
        if (manual) alert("无法连接到 GetGPU (" + getServer() + ")，请确认本地/服务器 GetGPU 已启动。");
      }},
    }});
  }}

  GM_registerMenuCommand("一键同步 Token 到 GetGPU", () => syncToken(true));
  GM_registerMenuCommand("修改 GetGPU 服务地址", () => {{
    const next = prompt("输入 GetGPU 地址（如 http://127.0.0.1:8765）", getServer());
    if (next && next.trim()) {{ GM_setValue("getgpu_server", next.trim()); alert("已保存，请点击同步测试"); }}
  }});
  GM_registerMenuCommand("修改同步密钥 (sync_key)", () => {{
    const next = prompt("输入 GetGPU 同步密钥", getKey());
    if (next && next.trim()) {{ GM_setValue("getgpu_key", next.trim()); alert("密钥已更新"); }}
  }});

  function mountButton() {{
    if (document.getElementById("getgpu-sync-btn")) return true;
    const host = document.body || document.documentElement;
    if (!host) return false;
    btn = document.createElement("button");
    btn.id = "getgpu-sync-btn";
    btn.type = "button";
    btn.textContent = "GetGPU 一键同步";
    Object.assign(btn.style, {{
      position: "fixed", right: "18px", bottom: "18px", zIndex: 2147483647,
      padding: "8px 14px", borderRadius: "999px", border: "none", cursor: "pointer",
      background: "#2563eb", color: "#fff", fontSize: "12px", fontWeight: "600",
      boxShadow: "0 4px 14px rgba(0,0,0,0.35)", fontFamily: "Segoe UI, Microsoft YaHei, sans-serif",
    }});
    btn.onclick = () => syncToken(true);
    host.appendChild(btn);
    setTimeout(() => {{ if (scanStorage() && !lastSyncedToken) syncToken(false); }}, 1500);
    return true;
  }}

  if (!mountButton()) {{
    window.addEventListener("DOMContentLoaded", mountButton);
    const timer = setInterval(() => {{ if (mountButton()) clearInterval(timer); }}, 400);
  }}
}})();
"""
