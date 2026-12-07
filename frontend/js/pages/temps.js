/* 钟表游丝校准台 · 温度补偿（只读已封链 / 未封不待办） */
(function () {
  const api = "/api/temps";
  const title = "温度补偿";

  async function refreshLamp() {
    const lamp = await WH.get(api + "/lamp");
    const el = document.getElementById("chain-lamp");
    el.innerHTML = `<span class="chip ${lamp.lamp === "green" ? "ok" : "warn"}">读链灯：${lamp.lamp === "green" ? "绿（有已封链）" : "红（无已封链）"}</span>` +
      ` <span class="muted">已封链 ${lamp.sealed_chains} · 待办 ${lamp.pending}</span>`;
    const pending = await WH.get(api + "/pending");
    WH.renderTable(document.getElementById("pending-table"), pending.items || [], ["chain_no", "bal_no", "sealed_at"]);
    const sel = document.getElementById("sealed-chain-select");
    sel.innerHTML = '<option value="">（无）</option>' +
      (lamp.chains || []).map((c) => `<option value="${c}">${c}</option>`).join("");
  }

  async function refresh() {
    const rows = await WH.get(api);
    WH.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "chain_no", "status", "note"]);
    const sum = await WH.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    await refreshLamp();
  }

  function bind() {
    WH.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => WH.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await WH.post(api, body);
        WH.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { WH.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await WH.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        WH.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { WH.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await WH.boot(title); await refresh(); }
      catch (e) { WH.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
