const $ = (id) => document.getElementById(id);
let latestData = null;

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(txt || `HTTP ${res.status}`);
  }
  return res.json();
}

function stateBadge(state) {
  const map = {
    ARMED: ["armed", "待命自动拿卡"],
    ACQUIRING: ["armed", "下单中"],
    MONITOR_ONLY: ["monitor", "已达标 · 仅监测"],
    PAUSED: ["paused", "已暂停"],
  };
  const [cls, label] = map[state] || ["", state];
  return `<span class="pill ${cls}">${esc(label)}</span>`;
}

function renderTasks(tasks) {
  if (!tasks.length) {
    $("tasksContainer").innerHTML =
      `<div class="meta">暂无策略，点击右上角「+ 新建策略」配置 3090/40系 自动拿卡与监测规则。</div>`;
    return;
  }
  $("tasksContainer").innerHTML = tasks.map((t) => {
    const dryTag = t.dry_run ? `<span class="pill dry">演习模式</span>` : "";
    const modeMap = {
      power_on_first: "优先开机已有实例，否则新租",
      new_only: "直接市场新租",
      power_on_only: "仅开机已有实例",
    };
    return `<div class="task-card">
      <div>
        <div class="task-title">${esc(t.name)} ${stateBadge(t.state)} ${dryTag}</div>
        <div class="task-sub">
          目标池：${esc(t.gpu_patterns.join(" > "))} ｜ 上限 ¥${t.max_price_per_hour}/时 ｜ 拿卡进度：<b>${t.acquired_cards} / ${t.quota_cards}</b> 张<br/>
          方式：${esc(modeMap[t.acquire_mode] || t.acquire_mode)} ｜ ${t.prefer_more_idle ? "防撞车(空卡多优先)" : "最低价优先"} ｜ ${t.only_when_zero_running ? "仅0卡触发首张" : "不足配额即补齐"}
          ${t.last_error ? `<br/><span style="color:#fca5a5">最近错误：${esc(t.last_error)}</span>` : ""}
        </div>
      </div>
      <div class="task-ops">
        <button class="btn" onclick="rearmTask('${esc(t.id)}')">重新武装</button>
        <button class="btn" onclick="monitorOnlyTask('${esc(t.id)}')">仅监测</button>
        <button class="btn" onclick="pauseTask('${esc(t.id)}')">${t.state === "PAUSED" ? "恢复" : "暂停"}</button>
        <button class="btn danger" onclick="deleteTask('${esc(t.id)}')">删除</button>
      </div>
    </div>`;
  }).join("");
}

function renderTables(data) {
  const runningCards = data.instances
    .filter((i) => ["running", "starting", "creating", "booting"].includes((i.status || "").toLowerCase()))
    .reduce((acc, i) => acc + Math.max(1, i.gpu_num || 1), 0);
  const marketIdle = data.machines.reduce((acc, m) => acc + (m.gpu_idle_num || 0), 0);
  $("statRunning").textContent = runningCards;
  $("statMarketIdle").textContent = marketIdle;
  $("statArmed").textContent = data.tasks.filter((t) => t.state === "ARMED").length;
  $("statMonitor").textContent = data.tasks.filter((t) => t.state === "MONITOR_ONLY").length;

  $("instancesBody").innerHTML = data.instances.length
    ? data.instances.map((i) => `<tr>
        <td>${esc(i.name || i.instance_uuid)}</td>
        <td>${esc(i.gpu_name)} x${i.gpu_num}</td>
        <td>${esc(i.region_sign)}</td>
        <td>${esc(i.status)}</td>
        <td>${i.machine_gpu_idle_num}</td>
      </tr>`).join("")
    : `<tr><td colspan="5" class="meta">当前暂无实例</td></tr>`;

  const kw = ($("marketFilter").value || "").trim().toLowerCase();
  const filtered = data.machines.filter((m) =>
    !kw || `${m.gpu_name} ${m.region_sign} ${m.region_name}`.toLowerCase().includes(kw)
  );
  $("marketBody").innerHTML = filtered.length
    ? filtered.map((m) => `<tr>
        <td>${esc(m.region_name || m.region_sign)}</td>
        <td><b>${esc(m.gpu_name)}</b></td>
        <td>${m.gpu_idle_num} / ${m.gpu_total_num}</td>
        <td>¥${Number(m.price_per_hour || 0).toFixed(2)}/时</td>
        <td>${esc(m.cuda_version)}</td>
      </tr>`).join("")
    : `<tr><td colspan="5" class="meta">暂无符合条件的空闲机器</td></tr>`;
}

function renderEvents(events) {
  $("eventsContainer").innerHTML = events.length
    ? events.map((e) => `<div class="event-item ${esc(e.level)}">
        <div><b>${esc(e.title)}</b> <span class="meta">${esc(e.created_at)}</span></div>
        ${e.detail ? `<div class="event-meta">${esc(e.detail)}</div>` : ""}
      </div>`).join("")
    : `<div class="meta">暂无日志记录</div>`;
}

async function refresh() {
  try {
    const data = await api("/api/overview");
    latestData = data;
    $("adapterBadge").textContent = data.adapter === "mock" ? "演示模式 (mock)" : "AutoDL 真实通道";
    const sBadge = $("speedBadge");
    if (data.poll_mode === "armed") {
      sBadge.textContent = `极速抢卡 ${data.armed_poll_interval_sec}s${data.direct_connect ? "·直连" : ""}`;
      sBadge.className = "pill armed";
    } else {
      sBadge.textContent = `常规监测 ${data.poll_interval_sec}s`;
      sBadge.className = "pill monitor";
    }
    const tInfo = data.token_info || {};
    const tBadge = $("tokenBadge");
    if (data.adapter === "autodl_web" || tInfo.exp) {
      const clsMap = { ok: "armed", expiring_soon: "paused", expired: "expired" };
      tBadge.textContent = tInfo.label || "未配置 Token";
      tBadge.title = tInfo.expires_at ? `过期时间: ${tInfo.expires_at}` : "";
      tBadge.className = "pill " + (clsMap[tInfo.status] || "");
    } else {
      tBadge.className = "pill hidden";
    }
    $("pollMeta").textContent = data.last_poll_at ? `上次同步: ${data.last_poll_at}` : "等待首次同步";
    $("btnTogglePause").textContent = data.paused ? "恢复轮询" : "暂停轮询";
    $("statusDot").className = "dot " + (data.last_error ? "error" : data.paused ? "paused" : "");
    if (data.last_error) {
      $("errorBanner").textContent = `状态异常：${data.last_error}`;
      $("errorBanner").classList.remove("hidden");
    } else {
      $("errorBanner").classList.add("hidden");
    }
    renderTasks(data.tasks);
    renderTables(data);
    renderEvents(data.events);
  } catch (err) {
    $("errorBanner").textContent = `无法连接后端：${err.message}`;
    $("errorBanner").classList.remove("hidden");
  }
}

window.rearmTask = async (id) => {
  if (!confirm("确定重置已拿卡计数并重新开启自动拿卡吗？")) return;
  await api(`/api/tasks/${id}/rearm`, { method: "POST", body: JSON.stringify({ reset_acquired: true }) });
  await refresh();
};
window.monitorOnlyTask = async (id) => {
  await api(`/api/tasks/${id}/monitor-only`, { method: "POST" });
  await refresh();
};
window.pauseTask = async (id) => {
  await api(`/api/tasks/${id}/toggle-pause`, { method: "POST" });
  await refresh();
};
window.deleteTask = async (id) => {
  if (!confirm("确认删除该策略任务？")) return;
  await api(`/api/tasks/${id}`, { method: "DELETE" });
  await refresh();
};

$("btnPollNow").onclick = async () => { await api("/api/poll", { method: "POST" }); await refresh(); };
$("btnTogglePause").onclick = async () => {
  const next = !(latestData && latestData.paused);
  await api(`/api/pause?paused=${next}`, { method: "POST" });
  await refresh();
};
$("marketFilter").oninput = () => latestData && renderTables(latestData);

$("btnOpenTaskModal").onclick = () => $("taskModal").classList.remove("hidden");
$("btnCloseTask").onclick = () => $("taskModal").classList.add("hidden");
$("imagePreset").onchange = (e) => {
  if (e.target.value) $("imageUuidInput").value = e.target.value;
};
$("taskForm").onsubmit = async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const split = (v) => String(v || "").split(",").map((s) => s.trim()).filter(Boolean);
  await api("/api/tasks", {
    method: "POST",
    body: JSON.stringify({
      name: fd.get("name"),
      gpu_patterns: split(fd.get("gpu_patterns")),
      regions: split(fd.get("regions")),
      max_price_per_hour: Number(fd.get("max_price_per_hour")),
      quota_cards: Number(fd.get("quota_cards")),
      gpu_num_per_instance: Number(fd.get("gpu_num_per_instance")),
      acquire_mode: fd.get("acquire_mode"),
      image_uuid: String(fd.get("image_uuid") || "").trim(),
      expand_data_disk_gb: Number(fd.get("expand_data_disk_gb") || 0),
      notify_cooldown_sec: Number(fd.get("notify_cooldown_sec") || 600),
      only_when_zero_running: fd.get("only_when_zero_running") === "on",
      prefer_more_idle: fd.get("prefer_more_idle") === "on",
      dry_run: fd.get("dry_run") === "on",
    }),
  });
  $("taskModal").classList.add("hidden");
  await refresh();
};

let loadedSettings = null;
$("btnOpenSettings").onclick = async () => {
  const s = await api("/api/settings");
  loadedSettings = s;
  const f = $("settingsForm");
  f.adapter.value = s.adapter;
  f.autodl_token.value = "";
  f.autodl_token.placeholder = s.has_autodl_token ? "已保存 Token（留空保持不变）" : "粘贴 AutoDL Authorization Token";
  f.sync_key.value = s.sync_key || "";
  f.armed_poll_interval_sec.value = s.armed_poll_interval_sec ?? 4;
  f.poll_interval_sec.value = s.poll_interval_sec;
  f.poll_jitter_sec.value = s.poll_jitter_sec;
  f.direct_connect.checked = s.direct_connect !== false;
  f.smtp_enabled.checked = s.smtp.enabled;
  f.smtp_host.value = s.smtp.host;
  f.smtp_port.value = s.smtp.port;
  f.smtp_use_ssl.checked = s.smtp.use_ssl;
  f.smtp_username.value = s.smtp.username;
  f.smtp_password.value = "";
  f.smtp_password.placeholder = s.smtp.has_password ? "已保存授权码（留空保持不变）" : "邮箱 SMTP 授权码";
  f.smtp_recipients.value = (s.smtp.recipients || []).join(", ");
  $("settingsResult").className = "result-box hidden";
  $("settingsModal").classList.remove("hidden");
};
$("btnCloseSettings").onclick = () => $("settingsModal").classList.add("hidden");
async function saveSettingsForm() {
  const f = $("settingsForm");
  const recipients = f.smtp_recipients.value.split(",").map((s) => s.trim()).filter(Boolean);
  loadedSettings = await api("/api/settings", {
    method: "PUT",
    body: JSON.stringify({
      adapter: f.adapter.value,
      autodl_token: f.autodl_token.value.trim(),
      autodl_base_url: (loadedSettings && loadedSettings.autodl_base_url) || "https://www.autodl.com",
      armed_poll_interval_sec: Number(f.armed_poll_interval_sec.value),
      poll_interval_sec: Number(f.poll_interval_sec.value),
      poll_jitter_sec: Number(f.poll_jitter_sec.value),
      direct_connect: f.direct_connect.checked,
      telegram: (loadedSettings && loadedSettings.telegram) || { enabled: false, bot_token: "", chat_id: "" },
      smtp: {
        enabled: f.smtp_enabled.checked,
        host: f.smtp_host.value.trim(),
        port: Number(f.smtp_port.value),
        use_ssl: f.smtp_use_ssl.checked,
        username: f.smtp_username.value.trim(),
        password: f.smtp_password.value.trim(),
        sender: f.smtp_username.value.trim(),
        recipients,
      },
    }),
  });
  await refresh();
}
$("settingsForm").onsubmit = async (e) => {
  e.preventDefault();
  await saveSettingsForm();
  $("settingsModal").classList.add("hidden");
};
function showSettingsResult(ok, text) {
  const box = $("settingsResult");
  box.textContent = text;
  box.className = "result-box " + (ok ? "ok" : "err");
}
$("btnTestAuth").onclick = async () => {
  const btn = $("btnTestAuth");
  btn.disabled = true;
  btn.textContent = "测试中...";
  showSettingsResult(true, "正在保存并检测 AutoDL 接口连通性，请稍候...");
  try {
    await saveSettingsForm();
    const r = await api("/api/settings/test-auth", { method: "POST" });
    showSettingsResult(r.ok, r.message);
  } catch (err) {
    showSettingsResult(false, `测试异常：${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "测试 Token";
  }
};
$("btnTestEmail").onclick = async () => {
  const btn = $("btnTestEmail");
  btn.disabled = true;
  btn.textContent = "发送中...";
  showSettingsResult(true, "正在保存并发送测试邮件，请稍候...");
  try {
    await saveSettingsForm();
    const r = await api("/api/settings/test-email", { method: "POST" });
    showSettingsResult(r.ok, r.message);
  } catch (err) {
    showSettingsResult(false, `发送异常：${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "发测试邮件";
  }
};

refresh();
setInterval(refresh, 5000);
