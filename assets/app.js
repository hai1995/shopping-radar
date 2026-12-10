/**
 * 购物捡漏雷达 · 前端渲染
 * 只读取同源静态文件 data/deals.json，不请求任何第三方 API，避免 CORS 问题。
 */
(function () {
  "use strict";

  var PLATFORM_CLASS = {
    拼多多: "pdd",
    多多: "pdd",
    美团: "mt",
    大众点评: "mt",
    京东: "jd",
    淘宝: "tb",
    天猫: "tb",
    淘特: "tb"
  };

  var state = {
    platform: "",
    price: "",
    keyword: "",
    onlyNew: false
  };

  var allDeals = [];
  var meta = {};
  var keywordTimer = null;

  var $ = function (id) {
    return document.getElementById(id);
  };

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;"
      }[ch];
    });
  }

  function safeUrl(value) {
    try {
      var url = new URL(String(value || ""), window.location.href);
      if (url.protocol === "http:" || url.protocol === "https:") {
        return url.href;
      }
    } catch (error) {
      /* 忽略非法链接 */
    }
    return "";
  }

  function formatPrice(value) {
    if (typeof value !== "number" || !isFinite(value)) {
      return "见原文";
    }
    if (value === 0) {
      return "¥0";
    }
    return "¥" + String(Number(value.toFixed(2)));
  }

  function formatTime(value, withYear) {
    var date = new Date(value);
    if (!value || isNaN(date.getTime())) {
      return "时间未知";
    }
    var options = withYear
      ? { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }
      : { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false };
    return new Intl.DateTimeFormat("zh-CN", options).format(date).replace(/\//g, "-");
  }

  function normalizeDeal(raw) {
    if (!raw || !raw.id) {
      return null;
    }
    var price = typeof raw.price === "number" && isFinite(raw.price) ? raw.price : null;
    return {
      id: String(raw.id),
      title: String(raw.title || "未命名线报"),
      url: String(raw.url || ""),
      description: String(raw.description || ""),
      source: String(raw.source || "未知来源"),
      platform: String(raw.platform || "线报"),
      price: price,
      price_text: String(raw.price_text || ""),
      tags: Array.isArray(raw.tags) ? raw.tags.map(String) : [],
      published_at: String(raw.published_at || ""),
      is_new: Boolean(raw.is_new)
    };
  }

  function cardHtml(deal) {
    var url = safeUrl(deal.url);
    var platformClass = PLATFORM_CLASS[deal.platform];
    var platformClassAttr = platformClass ? " platform-" + platformClass : "";
    var titleHtml = url
      ? '<a href="' + escapeHtml(url) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(deal.title) + "</a>"
      : escapeHtml(deal.title);

    var tagList = deal.tags.slice(0, 4);
    var tagsHtml = tagList
      .map(function (tag) {
        return '<span class="tag">' + escapeHtml(tag) + "</span>";
      })
      .join("");
    if (deal.tags.length > tagList.length) {
      tagsHtml += '<span class="tag tag-more">+' + (deal.tags.length - tagList.length) + "</span>";
    }

    var descHtml = deal.description
      ? '<p class="deal-desc">' + escapeHtml(deal.description) + "</p>"
      : "";

    var linkHtml = url
      ? '<a class="deal-link" href="' + escapeHtml(url) + '" target="_blank" rel="noopener noreferrer">去平台看看</a>'
      : '<span class="deal-link is-disabled">暂无可用链接</span>';

    return (
      '<article class="deal-card">' +
        '<div class="card-top">' +
          '<span class="platform' + platformClassAttr + '">' + escapeHtml(deal.platform) + "</span>" +
          (deal.is_new ? '<span class="badge-new">新发现</span>' : "") +
        "</div>" +
        '<h2 class="deal-title">' + titleHtml + "</h2>" +
        descHtml +
        '<div class="price-row">' +
          '<span class="price-label">到手价</span>' +
          '<span class="price">' + escapeHtml(formatPrice(deal.price)) + "</span>" +
        "</div>" +
        (tagsHtml ? '<div class="tags">' + tagsHtml + "</div>" : "") +
        '<div class="card-meta">来源：' + escapeHtml(deal.source) + " · " + escapeHtml(formatTime(deal.published_at, false)) + "</div>" +
        linkHtml +
      "</article>"
    );
  }

  function showEmpty(title, text, actionLabel, action) {
    $("deals").innerHTML = "";
    $("empty-title").textContent = title;
    $("empty-text").textContent = text;
    var button = $("empty-action");
    button.hidden = !actionLabel;
    button.textContent = actionLabel || "";
    button.onclick = action || null;
    $("empty").hidden = false;
  }

  function hideEmpty() {
    $("empty").hidden = true;
  }

  function updateStats(total, newCount, generatedAt) {
    $("stat-total").textContent = String(total);
    $("stat-new").textContent = String(newCount);
    $("stat-time").textContent = generatedAt ? formatTime(generatedAt, true) : "--";
  }

  function fillPlatforms() {
    var counts = {};
    allDeals.forEach(function (deal) {
      counts[deal.platform] = (counts[deal.platform] || 0) + 1;
    });
    var items = Object.keys(counts).sort(function (a, b) {
      return counts[b] - counts[a] || a.localeCompare(b, "zh-CN");
    });

    var select = $("filter-platform");
    select.innerHTML =
      '<option value="">全部平台</option>' +
      items
        .map(function (platform) {
          return '<option value="' + escapeHtml(platform) + '">' + escapeHtml(platform) + "（" + counts[platform] + "）</option>";
        })
        .join("");
    select.value = state.platform;
  }

  function applyFilters() {
    var keyword = state.keyword.trim().toLowerCase();
    var maxPrice = state.price ? Number(state.price) : null;

    var list = allDeals.filter(function (deal) {
      if (state.platform && deal.platform !== state.platform) {
        return false;
      }
      if (state.onlyNew && !deal.is_new) {
        return false;
      }
      if (maxPrice !== null) {
        if (typeof deal.price !== "number" || deal.price > maxPrice) {
          return false;
        }
      }
      if (keyword) {
        var haystack = [
          deal.title,
          deal.description,
          deal.platform,
          deal.source,
          deal.tags.join(" ")
        ]
          .join(" ")
          .toLowerCase();
        if (haystack.indexOf(keyword) === -1) {
          return false;
        }
      }
      return true;
    });

    if (!list.length) {
      $("result-count").textContent = allDeals.length
        ? "0 / " + allDeals.length + " 条符合筛选条件"
        : "暂无数据";
      showEmpty(
        allDeals.length ? "没有符合条件的线报" : "雷达已就绪，暂时没有线报",
        allDeals.length
          ? "试着放宽价格区间、切换平台，或清空关键词后再看看。"
          : "GitHub Actions 会定时扫描公开线报源。你也可以到 Actions 页面手动触发一次，稍后刷新本页。",
        allDeals.length ? "清空筛选" : "重新加载",
        allDeals.length ? resetFilters : loadData
      );
      return;
    }

    hideEmpty();
    $("deals").innerHTML = list.map(cardHtml).join("");
    $("result-count").textContent =
      list.length === allDeals.length
        ? "共 " + allDeals.length + " 条线报"
        : "筛选出 " + list.length + " / " + allDeals.length + " 条线报";
  }

  function resetFilters() {
    window.clearTimeout(keywordTimer);
    state.platform = "";
    state.price = "";
    state.keyword = "";
    state.onlyNew = false;
    $("filter-platform").value = "";
    $("filter-price").value = "";
    $("filter-keyword").value = "";
    $("filter-new").checked = false;
    applyFilters();
  }

  function bindEvents() {
    $("filter-platform").addEventListener("change", function (event) {
      state.platform = event.target.value;
      applyFilters();
    });

    $("filter-price").addEventListener("change", function (event) {
      state.price = event.target.value;
      applyFilters();
    });

    $("filter-keyword").addEventListener("input", function (event) {
      var value = event.target.value;
      window.clearTimeout(keywordTimer);
      keywordTimer = window.setTimeout(function () {
        state.keyword = value;
        applyFilters();
      }, 120);
    });

    $("filter-new").addEventListener("change", function (event) {
      state.onlyNew = event.target.checked;
      applyFilters();
    });

    $("filter-reset").addEventListener("click", resetFilters);
  }

  async function loadData() {
    $("result-count").textContent = "正在加载线报…";
    hideEmpty();

    try {
      var response = await fetch("data/deals.json", { cache: "no-store" });
      if (!response.ok) {
        throw new Error("HTTP " + response.status);
      }
      var data = await response.json();
      if (!data || !Array.isArray(data.deals)) {
        throw new Error("deals.json 格式不正确");
      }

      meta = data;
      allDeals = data.deals
        .map(normalizeDeal)
        .filter(function (deal) {
          return deal !== null;
        });

      var newCount = typeof data.new_count === "number"
        ? data.new_count
        : allDeals.filter(function (deal) { return deal.is_new; }).length;

      updateStats(
        typeof data.count === "number" ? data.count : allDeals.length,
        newCount,
        data.generated_at || ""
      );
      $("demo-note").hidden = !data.demo;
      $("demo-note").textContent = data.demo ? "演示数据" : "";

      fillPlatforms();
      applyFilters();

      if (Array.isArray(data.errors) && data.errors.length) {
        console.warn("部分线报源抓取失败：", data.errors);
      }
    } catch (error) {
      allDeals = [];
      meta = {};
      updateStats(0, 0, "");
      $("demo-note").hidden = true;
      $("demo-note").textContent = "";
      $("result-count").textContent = "数据加载失败";
      showEmpty(
        "暂时读不到线报数据",
        "原因：" + error.message + "。请通过 GitHub Pages 或本地 HTTP 服务访问；直接双击以 file:// 打开时，浏览器会阻止读取 JSON。",
        "重新加载",
        loadData
      );
    }
  }

  bindEvents();
  loadData();
})();
