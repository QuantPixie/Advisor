// The homepage only, after site.js. Light runs from the summit to the three outcomes, one story
// walks through its five steps, and screenshots open full size.

// A comparison is shown for a limited time after its check. The build leaves out an expired one,
// and this covers the days a build has been online.
const compared = $("#compare");
if (compared && new Date().toISOString().slice(0, 10) >= compared.dataset.until) compared.hidden = true;

{
  const scene = $(".scene"), canvas = scene.querySelector("canvas"), pen = canvas.getContext("2d");
  const beacon = $(".beacon"), cards = all(".outcome"), motion = $(".motion");
  const dim = 0.4, stay = 5200;
  let width = 0, height = 0, paths = [], active = cards.findIndex((card) => card.hasAttribute("data-on"));
  let light = cards.map((_, i) => (i === active ? 1 : dim));
  let paused = reduced.matches, visible = false, chosen = false, loop = null, last = 0, clock = 0, next = stay, settling = 0;

  // One soft dot, drawn once and stamped for every particle.
  const dot = document.createElement("canvas");
  dot.width = dot.height = 64;
  const ink = dot.getContext("2d"), glow = ink.createRadialGradient(32, 32, 0, 32, 32, 32);
  for (const [at, color] of [[0, "#fff"], [0.18, "#c5e2ff"], [0.45, "#4b8dffa0"], [1, "#285bf000"]]) glow.addColorStop(at, color);
  ink.fillStyle = glow;
  ink.fillRect(0, 0, 64, 64);

  let seed = 7;
  const random = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296;
  const spread = () => (random() + random() + random() + random() - 2) / 1.15;
  const particles = Array.from({ length: 2700 }, (_, i) => ({
    path: i % 3, at: random(), speed: 0.04 + random() * 0.075, off: spread(),
    size: 0.9 + random() ** 4 * 5, light: 0.35 + random() * 0.65, wave: random() * 6.3,
  }));

  // The cards make room for the open one, so the ends of the paths follow them.
  function measure() {
    const box = scene.getBoundingClientRect(), from = beacon.getBoundingClientRect();
    const x = from.left - box.left + from.width / 2, y = from.top - box.top + from.height / 2;
    paths = cards.map((card) => {
      const to = card.getBoundingClientRect();
      const endX = to.left - box.left, endY = to.top - box.top + Math.min(to.height / 2, 52), span = endX - x;
      return [x, y, x + span * 0.42, y + (endY - y) * 0.04, x + span * 0.5, endY, endX, endY];
    });
  }
  function resize() {
    const ratio = Math.min(2, devicePixelRatio || 1);
    width = scene.clientWidth;
    height = scene.clientHeight;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    measure();
    draw(0);
  }
  function along(path, t) {
    const u = 1 - t, a = u * u * u, b = 3 * u * u * t, c = 3 * u * t * t, d = t * t * t;
    return [a * path[0] + b * path[2] + c * path[4] + d * path[6], a * path[1] + b * path[3] + c * path[5] + d * path[7]];
  }
  // A step of zero redraws the current picture without moving anything.
  function draw(step) {
    // The light theme inverts the picture. Softer colors there turn into blue instead of black.
    const inverted = root.dataset.theme === "light";
    const colors = inverted ? ["#bcd4ff", "#8fbcff", "#a9caff"] : ["#fff", "#7db4ff", "#d5e9ff"];
    pen.clearRect(0, 0, width, height);
    pen.globalCompositeOperation = inverted ? "source-over" : "lighter";
    light = light.map((value, i) => {
      const goal = i === active ? 1 : dim;
      return step ? value + (goal - value) * Math.min(1, step * 5) : goal;
    });
    paths.forEach((path, i) => {
      const line = pen.createLinearGradient(path[0], 0, path[6], 0);
      colors.forEach((color, n) => line.addColorStop([0, 0.35, 1][n], color));
      pen.strokeStyle = line;
      for (const [weight, alpha] of [[14, 0.07], [5, 0.16], [1.6, 0.9]]) {
        pen.globalAlpha = alpha * light[i];
        pen.lineWidth = weight;
        pen.beginPath();
        pen.moveTo(path[0], path[1]);
        pen.bezierCurveTo(...path.slice(2));
        pen.stroke();
      }
    });
    const reach = Math.min(30, width * 0.026);
    const count = Math.min(particles.length, Math.round(Math.max(900, width * 1.9)));
    for (const p of particles.slice(0, count)) {
      p.at = (p.at + p.speed * step) % 1;
      const [x, y] = along(paths[p.path], p.at), taper = Math.sin(Math.PI * Math.min(1, p.at * 0.92 + 0.06));
      const lift = (p.off * reach + Math.sin(clock * 0.0011 + p.wave) * 3) * taper, r = p.size * (0.7 + 0.5 * taper);
      pen.globalAlpha = Math.min(1, p.light * light[p.path] * Math.min(1, p.at * 9) * Math.min(1, (1 - p.at) * 7 + 0.15));
      pen.drawImage(dot, x + lift * 0.25 - r, y + lift - r, r * 2, r * 2);
    }
    pen.globalAlpha = 1;
    pen.globalCompositeOperation = "source-over";
  }
  function choose(i) {
    active = i;
    settling = performance.now() + 800;
    cards.forEach((card, j) => {
      card.toggleAttribute("data-on", j === i);
      card.querySelector(".pick").setAttribute("aria-pressed", String(j === i));
    });
    run();
  }
  // The loop runs while the scene is moving on screen, or for the moment the cards take to settle.
  const moving = () => !paused && visible && !document.hidden;
  function frame(now) {
    const step = Math.min(0.05, (now - last) / 1000);
    last = now;
    if (now < settling) measure();
    if (moving()) {
      clock += step * 1000;
      if (!chosen && clock > next) {
        next = clock + stay;
        choose((active + 1) % cards.length);
      }
      draw(step);
    } else if (now < settling) draw(0);
    loop = moving() || now < settling ? requestAnimationFrame(frame) : null;
  }
  function run() {
    if (loop) return;
    last = performance.now();
    loop = requestAnimationFrame(frame);
  }
  function reflect() {
    body.classList.toggle("moving", moving());
    motion.toggleAttribute("data-paused", paused);
    motion.setAttribute("aria-label", paused ? motion.dataset.on : motion.dataset.off);
    if (moving()) run();
  }
  cards.forEach((card, i) => (card.querySelector(".pick").onclick = () => {
    chosen = true;
    choose(i);
  }));
  motion.onclick = () => {
    paused = !paused;
    reflect();
  };
  reduced.addEventListener("change", () => {
    paused = reduced.matches;
    reflect();
  });
  document.addEventListener("visibilitychange", reflect);
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    reflect();
  }).observe(scene);
  new ResizeObserver(resize).observe(scene);
  new MutationObserver(() => draw(0)).observe(root, { attributes: true, attributeFilter: ["data-theme"] });
  document.fonts.ready.then(resize);
  reflect();
}

// Five steps of one story. They play once when the section comes into view on a wide screen.
// Choosing a step hands control to the reader.
{
  const flow = $(".flow"), items = [...flow.children], replay = $(".replay"), wide = matchMedia("(min-width: 861px)");
  const pace = 4200;
  let at = 0, timer = null, begun = false;
  function show(n) {
    at = n;
    items.forEach((item, i) => {
      item.toggleAttribute("data-on", i === n);
      item.toggleAttribute("data-done", i < n);
      item.querySelector(".step").setAttribute("aria-pressed", String(i === n));
    });
  }
  function reflect() {
    const playing = timer !== null;
    flow.toggleAttribute("data-playing", playing);
    replay.dataset.state = playing ? "playing" : "idle";
    replay.lastElementChild.textContent = playing ? replay.dataset.pause : begun ? replay.dataset.again : replay.dataset.play;
  }
  function stop() {
    clearTimeout(timer);
    timer = null;
    reflect();
  }
  function play(from) {
    begun = true;
    clearTimeout(timer);
    show(from);
    timer = setTimeout(() => (from < items.length - 1 ? play(from + 1) : stop()), pace);
    reflect();
  }
  items.forEach((item, i) => (item.querySelector(".step").onclick = () => {
    begun = true;
    stop();
    show(i);
  }));
  replay.onclick = () => (timer === null ? play(at < items.length - 1 ? at : 0) : stop());
  replay.hidden = false;
  reflect();
  new IntersectionObserver(([entry], observer) => {
    if (!entry.isIntersecting) return stop();
    if (begun || reduced.matches || !wide.matches) return;
    play(0);
  }, { threshold: 0.6 }).observe(flow);
  wide.addEventListener("change", stop);
  reduced.addEventListener("change", stop);
  document.addEventListener("visibilitychange", () => document.hidden && stop());
}

// The AI's "buy" is crossed out as the section arrives.
if (!reduced.matches) {
  const veto = $(".veto");
  if (veto.getBoundingClientRect().top > innerHeight) {
    veto.classList.add("staged");
    new IntersectionObserver(([entry], observer) => {
      if (!entry.isIntersecting) return;
      veto.classList.remove("staged");
      observer.disconnect();
    }, { threshold: 0.35 }).observe(veto);
  }
}

const dialog = $("dialog");
all("[data-zoom]").forEach((shot) => (shot.onclick = () => {
  // Each step has a picture for either theme and either width. Enlarge the one on show.
  const source = [...shot.querySelectorAll("img")].find((image) => image.offsetParent);
  const image = new Image();
  image.alt = source.alt;
  image.src = source.currentSrc || source.src;
  image.width = source.currentSrc.includes("-tall") ? 780 : 1860;
  dialog.querySelector("div").replaceChildren(image);
  dialog.showModal();
  image.parentNode.scrollTo(0, 0);
}));
dialog.querySelector("button").onclick = () => dialog.close();
dialog.addEventListener("click", (event) => {
  if (event.target === dialog || event.target === dialog.querySelector("div")) dialog.close();
});
