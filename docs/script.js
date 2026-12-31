/* TranIT GitHub Pages interactive controls */

const showcaseMeta = {
  glossary: "02 · Glossary and pronouns · Locked entities",
  relationships: "02 · Glossary and pronouns · Pair speech rules",
  rules: "02 · Show rules · Naming style and custom instructions",
  usage: "02 · Usage and cost · 70.3% prompt cache hit",
  settings: "02 · Provider and setup · Masked keys and storage",
};

const showcaseKeys = Object.keys(showcaseMeta);

function selectShowcase(key) {
  if (!showcaseMeta[key]) return;
  document.querySelectorAll("[data-showcase]").forEach((b) => {
    const active = b.dataset.showcase === key;
    b.classList.toggle("is-active", active);
    b.setAttribute("aria-selected", String(active));
  });
  showcaseKeys.forEach((name) => {
    const img = document.getElementById(`showcase-img-${name}`);
    if (img) img.hidden = name !== key;
  });
  const metaEl = document.getElementById("showcase-meta");
  if (metaEl) metaEl.textContent = showcaseMeta[key];
}

document.querySelectorAll("[data-showcase]").forEach((btn) => {
  btn.addEventListener("click", () => selectShowcase(btn.dataset.showcase));
});

document.querySelectorAll("[data-showcase-pick]").forEach((card) => {
  const activate = () => {
    selectShowcase(card.dataset.showcasePick);
    const stage = document.getElementById("showcase");
    if (stage) stage.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  card.addEventListener("click", activate);
  card.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      activate();
    }
  });
});

// Benchmark tabs
document.querySelectorAll("[data-bench]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const key = btn.dataset.bench;
    document.querySelectorAll("[data-bench]").forEach((b) => {
      const active = b === btn;
      b.classList.toggle("is-active", active);
      b.setAttribute("aria-selected", String(active));
    });
    ["legacy", "vision", "scaling"].forEach((name) => {
      const el = document.getElementById(`bench-${name}`);
      if (el) el.hidden = name !== key;
    });
  });
});

// SHA-256 copy buttons
document.querySelectorAll("[data-copy]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const target = document.getElementById(btn.dataset.copy);
    if (!target) return;
    const value = target.textContent.trim();
    try {
      await navigator.clipboard.writeText(value);
      btn.textContent = "Copied";
      setTimeout(() => {
        btn.textContent = "Copy";
      }, 1600);
    } catch {
      btn.textContent = "Failed";
      setTimeout(() => {
        btn.textContent = "Copy";
      }, 1600);
    }
  });
});
