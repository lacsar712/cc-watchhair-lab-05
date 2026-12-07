/* 钟表游丝校准台 · 位差测（复测链 / 封档只读 / 联查对账） */
(function () {
  const api = "/api/positions";
  const title = "位差测";

  function formBody(form) {
    const fd = new FormData(form);
    const body = {};
    fd.forEach((v, k) => { body[k] = v; });
    return body;
  }

  async function refresh() {
    const rows = await WH.get(api);
    WH.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "chain_no", "status", "note"]);
    const sum = await WH.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    await refreshChains();
  }

  async function refreshChains() {
    const bal = document.getElementById("chain-bal").value.trim();
    const out = await WH.get(api + "/chains" + (bal ? "?bal_no=" + encodeURIComponent(bal) : ""));
    WH.renderTable(document.getElementById("chain-table"), out.items || [], ["chain_no", "bal_no", "state", "sealed_at"]);
    const rec = out.reconcile || {};
    const ok = rec.ok ? '<span class="chip ok">对账通过</span>' : '<span class="chip warn">对账不平</span>';
    document.getElementById("chain-reconcile").textContent = JSON.stringify(rec, null, 2);
    document.getElementById("chain-reconcile").insertAdjacentHTML("afterbegin", ok + "\n");
  }

  async function submitRetest(url, form, okText) {
    try {
      await WH.post(url, formBody(form));
      WH.flash(okText, false);
      form.reset();
      await refresh();
    } catch (ex) {
      // 拒因落在位差详情：刷新后仍能在链详情里查到本次拒绝记录
      WH.flash(ex.message || String(ex), true);
      await refresh();
    }
  }

  function bind() {
    WH.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => WH.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        await WH.post(api, formBody(e.target));
        WH.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { WH.flash(ex, true); }
    };
    document.getElementById("retest-form").onsubmit = async (e) => {
      e.preventDefault();
      await submitRetest(api + "/retest", e.target, "复测已落地：前次链封档、新链进正式");
    };
    document.getElementById("intent-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const out = await WH.post(api + "/retest-intent", formBody(e.target));
        WH.flash("复测意图已沉册（正式零改，待升正）", false);
        e.target.reset();
        await refresh();
      } catch (ex) {
        WH.flash(ex.message || String(ex), true);
        await refresh();
      }
    };
    document.getElementById("btn-chains").onclick = () => refreshChains().catch((e) => WH.flash(e, true));
    document.getElementById("btn-chain-detail").onclick = async () => {
      try {
        const no = document.getElementById("chain-detail-no").value.trim();
        if (!no) return;
        const out = await WH.get(api + "/chains/" + encodeURIComponent(no));
        document.getElementById("chain-detail").textContent = JSON.stringify(out, null, 2);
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
