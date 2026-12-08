const task = await taskSpace("%SPACE%");
const page = (await task.pages())[0] || (await task.newPage());
await page.goto(%URL%, { waitUntil: "domcontentloaded", timeout: 45000 }).catch(() => {});
await page.waitForTimeout(8000);
const r = await page.evaluate(() => {
  const v = document.querySelector('video');
  const like = document.body.innerText.match(/作品\s*(\d+)|点赞\s*(\d+)/);
  return {
    title: document.title,
    src: v ? (v.currentSrc || v.src || "") : "",
    duration: v && v.duration ? v.duration : 0
  };
});
console.log(JSON.stringify(r));
