/* ==========================================================================
   《缺口》前端逻辑 site.js
   数据约定:所有动态内容只读 data/ 下的 JSON。
   加载顺序固定为 <name>.json → <name>.mock.json,真实数据落地后放同名
   .json 即可覆盖 mock,HTML 零改动。数据文件带 "MOCK": true 时页面会
   显示示例数据提示条。
   ========================================================================== */
(function () {
  "use strict";

  var LANG_LABEL = { zh: "中文", en: "英文" };

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fetchJSON(url) {
    return fetch(url).then(function (r) {
      if (!r.ok) throw new Error(url + " " + r.status);
      return r.json();
    });
  }

  /* 先正式文件,后 mock 文件 */
  function loadData(base) {
    return fetchJSON("data/" + base + ".json").catch(function () {
      return fetchJSON("data/" + base + ".mock.json");
    });
  }

  function loadConceptShard(key) {
    return fetchJSON("data/concepts/shard-" + key + ".json").catch(function () {
      return fetchJSON("data/concepts/shard-" + key + ".mock.json");
    });
  }

  /* 分片键:概念名首字 → ASCII 小写字母本身;其余字符 → "u"+码点十六进制 */
  function shardKey(name) {
    var ch = String(name || "").charAt(0);
    if (!ch) return "";
    if (/[a-zA-Z]/.test(ch)) return ch.toLowerCase();
    return "u" + ch.codePointAt(0).toString(16);
  }

  function mockBanner(data, el) {
    if (data && data.MOCK && el) {
      el.innerHTML = '<p class="mock-banner">示例数据 · 本页结构与字段已按正式管线定版,' +
        '回测 B 结果灌入后将替换为正式数据,未命中案例同样完整列出。</p>';
    }
  }

  /* ---------- 曲线:计数列 → 480×120 点列(契约:viewBox 固定 480×120) ---------- */
  function pointsFromCounts(counts) {
    var w = 480, top = 10, bottom = 112;
    var max = Math.max.apply(null, counts.concat([1]));
    var n = counts.length;
    return counts.map(function (c, i) {
      var x = n === 1 ? 0 : (i / (n - 1)) * w;
      var y = bottom - (c / max) * (bottom - top);
      return x.toFixed(1) + "," + y.toFixed(1);
    }).join(" ");
  }

  function trendFacts(years, counts) {
    var peak = 0;
    counts.forEach(function (c, i) { if (c > counts[peak]) peak = i; });
    return {
      first_year: years[0], last_year: years[years.length - 1],
      peak_year: years[peak], peak_count: counts[peak]
    };
  }

  function trendSVG(card) {
    var t = card.trend;
    var pa = t.a_points || pointsFromCounts(t.a);
    var pb = t.b_points || pointsFromCounts(t.b);
    var fa = trendFacts(t.years, t.a), fb = trendFacts(t.years, t.b);
    function factRow(f) {
      return '<dl class="trend__fact-row">' +
        '<div class="trend__fact"><dt>首年</dt><dd class="num">' + f.first_year + '</dd></div>' +
        '<div class="trend__fact"><dt>末年</dt><dd class="num">' + f.last_year + '</dd></div>' +
        '<div class="trend__fact"><dt>峰值</dt><dd class="num">' + f.peak_year + '（' + f.peak_count + ' 篇）</dd></div></dl>';
    }
    return '<figure><svg class="trend__svg" viewBox="0 0 480 120" role="img" aria-label="两个概念的逐年篇数曲线">' +
      '<line class="trend__axis" x1="0" y1="119.5" x2="480" y2="119.5"/>' +
      '<polyline class="trend__line trend__line--b" data-points="' + pb + '" points="' + pb + '"/>' +
      '<polyline class="trend__line trend__line--a" data-points="' + pa + '" points="' + pa + '"/></svg>' +
      '<figcaption class="trend__legend"><span class="trend__key">' + esc(card.pair.a.name) + '</span>' +
      '<span class="trend__key trend__key--b">' + esc(card.pair.b.name) + '</span></figcaption>' +
      '<div class="trend__facts">' + factRow(fa) + factRow(fb) + '</div></figure>';
  }

  /* ---------- 模板生成的角色文案(不取数据里的自由文本) ---------- */
  function stepLabel(step, card) {
    if (step === 1) return "第一步 · 与「" + card.pair.a.name + "」共现";
    if (step === 2) return "第二步 · 与「" + card.pair.b.name + "」共现";
    return "—";
  }
  function routeReason(item, card) {
    if (item.step === 1) return "证据链第一步 · 桥梁论文";
    if (item.step === 2) return "证据链第二步 · 桥梁论文";
    if (item.step === 3) return "验证论文 · 2019 年后检出共现";
    return "";
  }

  /* ---------- 选题卡渲染(结构与 frontend/card.html 骨架一致,已执行 README 修正) ---------- */
  function renderCard(card) {
    var a = card.pair.a, b = card.pair.b;
    var tag = card.state === "hit"
      ? '<p class="tag tag--hit">按预定规则排名第 <span class="num">' + card.rank + '</span> 位</p>'
      : '<p class="tag tag--miss">回测未命中</p>';
    function node(c) {
      /* 修正 4:副行只标语言,不暗示跨语种对齐 */
      return '<span class="pair__node"><span class="pair__name">' + esc(c.name) + '</span>' +
        '<span class="pair__sub">' + esc(LANG_LABEL[c.lang] || "") + '</span></span>';
    }
    var chain = '<ol class="chain__list">' +
      '<li class="chain__node">' + esc(a.name) + '</li>' +
      '<li class="chain__edge"><span class="chain__line" aria-hidden="true"></span>' +
      '<span class="chain__count"><span class="num">' + card.chain.edge1_papers + '</span> 篇</span></li>' +
      '<li class="chain__node">' + esc(card.chain.mid) + '</li>' +
      '<li class="chain__edge"><span class="chain__line" aria-hidden="true"></span>' +
      '<span class="chain__count"><span class="num">' + card.chain.edge2_papers + '</span> 篇</span></li>' +
      '<li class="chain__node">' + esc(b.name) + '</li></ol>';
    /* 修正 3:论文表列为 标题/年份/语言/来源/所属步骤,无"期刊"列 */
    var rows = card.papers.map(function (p) {
      var title = p.url
        ? '<a href="' + esc(p.url) + '">' + esc(p.title) + '</a>'
        : esc(p.title);
      return '<tr><td>' + title + '</td><td class="papers__year num">' + p.year + '</td>' +
        '<td>' + esc(p.lang) + '</td><td class="papers__venue">' + esc(p.source) + '</td>' +
        '<td>' + esc(stepLabel(p.step, card)) + '</td></tr>';
    }).join("");
    var route = card.route.map(function (r) {
      var title = r.url
        ? '<a class="route__title" href="' + esc(r.url) + '">' + esc(r.title) + '</a>'
        : '<span class="route__title">' + esc(r.title) + '</span>';
      return '<li class="route__item">' + title +
        '<span class="route__why">' + esc(routeReason(r, card)) + '</span></li>';
    }).join("");
    return '<article class="card" data-state="' + card.state + '">' +
      '<header class="card__head"><div class="card__pair"><h2 class="pair">' +
      node(a) + '<span class="pair__link" role="img" aria-label="两个概念在本库中未共现"></span>' + node(b) +
      '</h2></div>' + tag + '</header>' +
      '<p class="card__scope">在本库 952 万篇论文标题与摘要中未检出共现。</p>' +
      '<section class="sec"><h3 class="sec__title">两步证据链</h3>' + chain + '</section>' +
      '<section class="sec"><h3 class="sec__title">路径论文</h3><div class="papers-wrap">' +
      '<table class="papers"><thead><tr><th scope="col">标题</th><th scope="col">年份</th>' +
      '<th scope="col">语言</th><th scope="col">来源</th><th scope="col">所属步骤</th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table></div></section>' +
      '<section class="sec"><h3 class="sec__title">逐年热度</h3>' + trendSVG(card) + '</section>' +
      '<section class="sec"><h3 class="sec__title">阅读路线</h3><ol class="route">' + route + '</ol></section>' +
      '<footer class="card__foot"><a class="btn btn--secondary" href="card.html?id=' +
      encodeURIComponent(card.id) + '">查看与导出</a></footer></article>';
  }

  /* ---------- 导出:客户端生成 Markdown / CSV / BibTeX ---------- */
  function cardMarkdown(card) {
    var lines = [];
    lines.push("# 选题卡 · " + card.pair.a.name + " × " + card.pair.b.name);
    lines.push("");
    lines.push(card.state === "hit"
      ? "状态:回测命中 · 按预定规则排名第 " + card.rank + " 位 · 验证年份 " + card.verify_year
      : "状态:回测未命中");
    lines.push("口径:在本库 952 万篇论文标题与摘要中未检出共现。");
    lines.push("");
    lines.push("## 两步证据链");
    lines.push(card.pair.a.name + " —(" + card.chain.edge1_papers + " 篇)— " +
      card.chain.mid + " —(" + card.chain.edge2_papers + " 篇)— " + card.pair.b.name);
    lines.push("");
    lines.push("## 路径论文");
    lines.push("| 标题 | 年份 | 语言 | 来源 | 所属步骤 |");
    lines.push("|---|---|---|---|---|");
    card.papers.forEach(function (p) {
      lines.push("| " + p.title + " | " + p.year + " | " + p.lang + " | " +
        p.source + " | " + stepLabel(p.step, card) + " |");
    });
    lines.push("");
    lines.push("## 阅读路线");
    card.route.forEach(function (r, i) {
      lines.push((i + 1) + ". " + r.title + "（" + routeReason(r, card) + "）");
    });
    return lines.join("\n");
  }
  function cardCSV(card) {
    function q(s) { return '"' + String(s == null ? "" : s).replace(/"/g, '""') + '"'; }
    var lines = ["标题,年份,语言,来源,所属步骤"];
    card.papers.forEach(function (p) {
      lines.push([q(p.title), p.year, q(p.lang), q(p.source), q(stepLabel(p.step, card))].join(","));
    });
    return lines.join("\n");
  }
  function cardBibTeX(card) {
    var seen = {}, out = [];
    card.papers.concat(card.route).forEach(function (p, i) {
      if (seen[p.title]) return; seen[p.title] = 1;
      out.push("@misc{quekou_" + card.id + "_" + (i + 1) + ",\n" +
        "  title = {" + p.title + "},\n" +
        (p.year ? "  year = {" + p.year + "},\n" : "") +
        "  note = {来源:" + (p.source || "见路径论文表") + ";经《缺口》证据链检出}\n}");
    });
    return out.join("\n\n");
  }
  function download(name, text, mime) {
    var blob = new Blob([text], { type: mime + ";charset=utf-8" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 100);
  }
  function exportCard(card, fmt) {
    if (fmt === "md") download("quekou-" + card.id + ".md", cardMarkdown(card), "text/markdown");
    else if (fmt === "csv") download("quekou-" + card.id + "-papers.csv", cardCSV(card), "text/csv");
    else if (fmt === "bib") download("quekou-" + card.id + ".bib", cardBibTeX(card), "text/plain");
  }

  /* ---------- 概念检索:按首字分片 fetch,再按前缀过滤 ---------- */
  function searchConcepts(prefix) {
    prefix = String(prefix || "").trim();
    if (!prefix) return Promise.resolve([]);
    var key = shardKey(prefix);
    return loadConceptShard(key).then(function (data) {
      return (data.concepts || []).filter(function (c) {
        return c.name.indexOf(prefix) === 0;
      });
    }).catch(function () { return []; });
  }

  function loadConcept(name) {
    return loadConceptShard(shardKey(name)).then(function (data) {
      var found = (data.concepts || []).filter(function (c) { return c.name === name; });
      if (!found.length) throw new Error("concept not found");
      return { concept: found[0], MOCK: !!data.MOCK };
    });
  }

  /* ---------- 哈希复制按钮 ---------- */
  function initHashCopy() {
    document.querySelectorAll(".hashcopy").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var full = btn.getAttribute("data-hash");
        var done = function () {
          var old = btn.textContent;
          btn.textContent = "已复制完整值";
          setTimeout(function () { btn.textContent = old; }, 1200);
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(full).then(done, done);
        } else { done(); }
      });
    });
  }
  document.addEventListener("DOMContentLoaded", initHashCopy);

  window.Quekou = {
    esc: esc, loadData: loadData, shardKey: shardKey, mockBanner: mockBanner,
    pointsFromCounts: pointsFromCounts, trendFacts: trendFacts,
    renderCard: renderCard, exportCard: exportCard,
    searchConcepts: searchConcepts, loadConcept: loadConcept,
    LANG_LABEL: LANG_LABEL
  };
})();
