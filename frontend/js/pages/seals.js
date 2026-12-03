/* 冷链跨段 · 路段铅封 */
(function () {
  const SEAL_STATUS = { "完好": "st-ok", "断封": "st-bad" };
  const REASON_STATUS = { "跳号": "st-bad", "重号": "st-bad", "格式错": "st-warn", "入册": "st-ok" };

  function esc(v) { return CS.esc(v); }

  function renderContinuity(data) {
    const out = document.getElementById("seal-continuity-out");
    if (!out) return;
    const c = data.continuity || {};
    const light = data.light || {};
    const last = (c.formal_numbers || []).slice(-1)[0] || "无";
    let text = `上一枚封号：${last}\n`;
    text += `正式集合：${(c.formal_numbers || []).join("、") || "空"}\n`;
    text += `连续灯：${light.light || "未知"} — ${light.text || ""}\n`;
    if ((c.gaps || []).length) {
      text += "\n空档（未入正式铅封）：\n";
      c.gaps.forEach((g) => {
        text += `- ${g.from}${g.to !== g.from ? " ~ " + g.to : ""} 缺 ${g.missing.join("、")}\n`;
      });
    } else {
      text += "\n空档：无\n";
    }
    if ((c.duplicates || []).length) {
      text += "\n重号（旁路双写轨）：\n";
      c.duplicates.forEach((d) => {
        text += `- ${d.numbers.map((n) => "SEAL-" + n).join("、")}（${d.fingerprints} 条指纹）\n`;
      });
    }
    out.textContent = text;
  }

  function renderJumps(data) {
    const host = document.getElementById("seal-jump-table");
    if (!host) return;
    const rows = data.jumps || [];
    if (!rows.length) {
      host.innerHTML = '<p class="empty">旁路账册暂无记录</p>';
      return;
    }
    let html = "<table><thead><tr><th>编号</th><th>尝试封号</th><th>箱号</th><th>拒因</th><th>原因</th><th>操作</th></tr></thead><tbody>";
    for (const r of rows) {
      const cls = REASON_STATUS[r.reason_code] || "st-neutral";
      html += "<tr>";
      html += `<td>${esc(r.id)}</td>`;
      html += `<td>${esc(r.attempted_seal_no)}</td>`;
      html += `<td>${esc(r.box_code)}</td>`;
      html += `<td><span class="badge ${cls}">${esc(r.reason_code)}</span></td>`;
      html += `<td>${esc(r.reason)}</td>`;
      html += `<td><button type="button" class="btn-sm" data-jump-id="${esc(r.id)}">详情</button></td>`;
      html += "</tr>";
    }
    html += "</tbody></table>";
    host.innerHTML = html;
    host.querySelectorAll("[data-jump-id]").forEach((btn) => {
      btn.addEventListener("click", () => showJump(btn.getAttribute("data-jump-id")));
    });
  }

  async function showJump(id) {
    const out = document.getElementById("seal-jump-detail");
    if (!out) return;
    try {
      const data = await CS.api("GET", `/api/seals/jumps/${id}`);
      const j = data.jump;
      out.textContent =
        `封详情 #${j.id}\n尝试封号：${j.attempted_seal_no}\n箱号：${j.box_code}\n路段：${j.route_seg}\n` +
        `拒因：${j.reason_code}\n原因：${j.reason}\n指纹：${j.fingerprint}\n操作人：${j.actor}\n时间：${j.created_at}`;
    } catch (e) {
      out.textContent = String(e.message || e);
    }
  }

  async function reload() {
    const data = await CS.api("GET", "/api/seals");
    CS.renderTable(document.getElementById("data-table"), data.items, [
      "id", "seal_no", "box_code", "route_seg", "status", "sealed_at",
    ]);
    CS.wireStatusButtons("/api/seals", reload);

    // 列表里标出空档/拒写，而不是只看状态涂绿
    const marks = (data.page && data.page.gap_marks) || [];
    if (marks.length) {
      const host = document.getElementById("data-table");
      const note = document.createElement("p");
      note.className = "chain-note gap-mark";
      note.textContent =
        "空档/拒写标记：" +
        marks.map((m) => (m.kind === "拒写" ? `拒写 ${m.attempted_seal_no}（${m.reason_code}）` :
          m.kind === "空档" ? `空档 ${m.from}${m.to !== m.from ? "~" + m.to : ""}` : `重号 ${m.numbers.join("、")}`)).join("；");
      host.prepend(note);
    }

    const cont = await CS.api("GET", "/api/seals/continuity");
    const last = (cont.continuity.formal_numbers || []).slice(-1)[0] || "无";
    const wm = document.getElementById("seal-watermark");
    if (wm) wm.textContent = `上一枚封号：${last} · 连续灯：${cont.light.light}`;
    renderContinuity(cont);
    renderJumps(cont);

    const s = await CS.api("GET", "/api/seals/summary");
    const el = document.getElementById("summary-box");
    if (el) {
      el.textContent = `标题：${s.title}\n总数：${s.total}\n按状态：${JSON.stringify(s.by_status, null, 2)}`;
    }
    await CS.loadOverview();
  }

  async function takeNext() {
    if (!CS.canWrite()) {
      CS.flash("观察员只读", true);
      return;
    }
    const box = (document.getElementById("take-box")?.value || "").trim();
    const seg = (document.getElementById("take-seg")?.value || "").trim();
    if (!box || !seg) {
      CS.flash("取号须填箱号与路段", true);
      return;
    }
    try {
      const data = await CS.api("POST", "/api/seals/take-next", { box_code: box, route_seg: seg });
      CS.flash(`已取连续号 ${data.item.seal_no}`);
      await reload();
    } catch (e) {
      CS.flash(String(e.message || e), true);
      await reload();
    }
  }

  document.getElementById("action-form")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!CS.canWrite()) {
      CS.flash("观察员只读", true);
      return;
    }
    const body = Object.fromEntries(new FormData(ev.target).entries());
    try {
      await CS.api("POST", "/api/seals", body);
      CS.flash("已写入正式铅封册");
      ev.target.reset();
      await reload();
    } catch (e) {
      const out = document.getElementById("seal-jump-detail");
      if (out) out.textContent = `拒写：${String(e.message || e)}\n详情见上方旁路账册。`;
      CS.flash(String(e.message || e), true);
      await reload();
    }
  });

  document.getElementById("btn-refresh")?.addEventListener("click", () => reload());
  document.getElementById("btn-jump-refresh")?.addEventListener("click", () => reload());
  document.getElementById("btn-take-next")?.addEventListener("click", () => takeNext());
  document.getElementById("btn-cross")?.addEventListener("click", () => CS.loadOverview());

  CS.ready(async () => {
    CS.mountDrawer("seals");
    await reload();
  });
})();
