const task = await taskSpace("jintiexia-x-article");
const page = (await task.pages())[0] || (await task.newPage());
await page.goto(%URL%, { waitUntil: "domcontentloaded", timeout: 45000 }).catch(() => {});
await page.waitForTimeout(9000);
const r = await page.evaluate(() => {
  // X 文章正文在 article 元素里；普通帖子没有
  const art = document.querySelector('article');
  const body = document.body.innerText || "";
  return {
    title: document.title.replace(/\s*\/\s*X\s*$/, "").trim(),
    text: art ? art.innerText : "",
    body: body,
  };
});
const { writeFile } = await import("node:fs/promises");
await writeFile(%OUT%, JSON.stringify(r), "utf8");
console.log("x-article len=" + (r.text||"").length);
