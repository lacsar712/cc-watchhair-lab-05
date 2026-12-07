/* 钟表游丝校准台 · 等时性测 */
(function () {
  const api = "/api/isochrons";
  const title = "等时性测";
  async function refresh() {
    const rows = await WH.get(api);
    WH.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "bal_no", "status", "note"]);
    const sum = await WH.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    await refreshRetest();
  }

  async function refreshRetest() {
    const bal = document.getElementById("retest-bal").value.trim();
    if (!bal) { document.getElementById("retest-state").textContent = "输入机芯后查询是否仍可复测"; return; }
    const st = await WH.get(api + "/retest-state?bal_no=" + encodeURIComponent(bal));
    document.getElementById("retest-state").innerHTML =
      `<span class="chip ${st.retestable ? "ok" : "warn"}">${st.retestable ? "仍可复测" : "已复测（前次链已封）"}</span>` +
      ` <span class="muted">活链：${(st.live_chains || []).join("、") || "无"} · 已封链：${(st.sealed_chains || []).join("、") || "无"}</span>`;
  }
  function bind() {
    WH.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => WH.flash(e, true));
    document.getElementById("btn-retest-state").onclick = () => refreshRetest().catch((e) => WH.flash(e, true));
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
