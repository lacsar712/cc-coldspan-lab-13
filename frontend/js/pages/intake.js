/* 冷链跨段 · 到件收货 */
(function () {
  CS.bindPage({
    active: 'intake',
    apiBase: '/api/intake',
    preferredKeys: ['id', 'lot_no', 'box_code', 'lane_code', 'product_sku', 'qty', 'status'],
    formMap: {
      qty: (v) => Number(v),
    },
  });

  // 到件页只核对批次与封号锁，不替铅封页判连续。
  document.getElementById('btn-batch')?.addEventListener('click', async () => {
    const out = document.getElementById('batch-out');
    const box = (document.getElementById('batch-box')?.value || '').trim();
    if (!out) return;
    if (!box) {
      out.textContent = '请先填箱号';
      return;
    }
    try {
      const data = await CS.api('GET', `/api/intake/batch/${encodeURIComponent(box)}`);
      const b = data.batch;
      const lock = data.seal_lock;
      out.textContent =
        `箱号：${b.box_code}\n批号：${b.lot_no}\n廊道：${b.lane_code}\n品规：${b.product_sku}\n` +
        `件数：${b.qty}\n到件状态：${b.status}\n` +
        `封号锁：${lock.locked ? '占用中（' + lock.holder + '）' : '空闲'}`;
    } catch (e) {
      out.textContent = String(e.message || e);
    }
  });
})();
