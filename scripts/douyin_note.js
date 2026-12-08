const task = await taskSpace("jintiexia-douyin-note");
const page = (await task.pages())[0] || (await task.newPage());
await page.goto(%URL%, { waitUntil: "domcontentloaded", timeout: 45000 }).catch(() => {});
await page.waitForTimeout(8000);

// 1) 循环点「展开」把长文撑开
let expanded = 0;
for (let i = 0; i < 6; i++) {
  const n = await page.evaluate(() => {
    const btns = [...document.querySelectorAll('button, span, div, a')].filter(e => {
      const t = (e.innerText || "").trim();
      return (t === "展开" || t === "展开全部" || t === "全文") && e.offsetParent !== null;
    });
    btns.forEach(b => { try { b.click(); } catch (e) {} });
    return btns.length;
  });
  expanded += n;
  if (!n) break;
  await page.waitForTimeout(1200);
}
await page.waitForTimeout(1500);

const r = await page.evaluate(() => {
  const body = document.body.innerText || "";
  // 页面标题就是文案首句，用它做起点锚
  let start = document.title.replace(/\s*-\s*抖音\s*$/, "").trim();
  let anchor = start.slice(0, 16);
  if (anchor.length < 6) anchor = "";

  // 最内层：包含锚点且文本最短的元素
  let best = null, bestLen = Infinity;
  const sel = anchor ? '*' : null;
  if (sel) {
    document.querySelectorAll(sel).forEach(el => {
      const t = el.innerText || "";
      if (t.includes(anchor) && t.length > 200 && t.length < bestLen) {
        bestLen = t.length; best = el;
      }
    });
  }
  let text = best ? best.innerText : body;

  // 剥掉前面导航（从锚点开始）
  if (anchor) {
    const i = text.indexOf(anchor);
    if (i > 0 && i < 300) text = text.slice(i);
  }

  // 剥掉尾部推荐流：文案结尾是话题标签，后面紧跟播放数/下一条作者
  // 找最后一组 #话题 的位置，截到那里
  const tags = [...text.matchAll(/#[^#\n\s]{2,20}/g)];
  if (tags.length) {
    const last = tags[tags.length - 1];
    const cut = last.index + last[0].length;
    if (text.length - cut < 2000) text = text.slice(0, cut);   // 后面残留不多才切
  }

  const imgs = [...document.querySelectorAll('img')]
    .map(i => ({ src: i.src, w: i.naturalWidth, h: i.naturalHeight }))
    .filter(o => {
      if (o.w < 300) return false;
      if (o.src.includes('/media/')) return false;          // 站点 UI 素材
      if (o.src.includes('byteimg.com')) return false;      // UI 图标
      return o.src.includes('douyinpic.com') || o.src.includes('aweme');
    })
    .map(o => o.src).slice(0, 12);

  return { text, doc_title: document.title, imgs, expanded: true };
});

const { writeFile } = await import("node:fs/promises");
await writeFile(%OUT%, JSON.stringify(r), "utf8");
console.log("note ok len=" + r.text.length + " imgs=" + r.imgs.length);
