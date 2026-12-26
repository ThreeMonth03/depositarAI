// Draw the diagrams of a page, and let the reader move and enlarge them.
import elk from "layout-elk";
import Panzoom from "panzoom";

const words = JSON.parse(document.getElementById("diagram-words").textContent);
const STEP = 60;
const MOVES = {
  ArrowLeft: [STEP, 0],
  ArrowRight: [-STEP, 0],
  ArrowUp: [0, STEP],
  ArrowDown: [0, -STEP],
};

mermaid.registerLayoutLoaders(elk);
mermaid.initialize({
  startOnLoad: false,
  layout: "elk",
  theme: "neutral",
  flowchart: { subGraphTitleMargin: { top: 6, bottom: 14 } },
});

// Mermaid centers the title of a frame, where the arrows run through it.
function titlesToTheLeft(drawing) {
  for (const frame of drawing.querySelectorAll("g.cluster")) {
    const { x, y, width } = frame.querySelector("rect").getBBox();
    const title = frame.querySelector(".cluster-label");
    title.setAttribute("transform", `translate(${x + 14}, ${y + 8})`);
    title.firstElementChild.setAttribute("width", width - 28);
    Object.assign(title.querySelector("div").style, {
      display: "block",
      textAlign: "start",
    });
  }
}

// The reader keeps the diagram open beside the source of a box.
function linksInNewTabs(drawing) {
  for (const link of drawing.querySelectorAll("a")) {
    link.setAttribute("target", "_blank");
    link.setAttribute("rel", "noopener");
  }
}

function button(text, action) {
  const made = document.createElement("button");
  made.type = "button";
  made.textContent = text;
  made.addEventListener("click", action);
  return made;
}

function addControls(figure, view, drawing) {
  const zoom = Panzoom(drawing, {
    canvas: true,
    minScale: 0.5,
    maxScale: 8,
    // One finger still scrolls the page past the diagram.
    touchAction: "pan-y",
  });
  const isFull = () => document.fullscreenElement === figure;
  const keys = { "+": zoom.zoomIn, "=": zoom.zoomIn, "-": zoom.zoomOut };

  view.addEventListener("wheel", (event) => {
    if (event.ctrlKey || event.metaKey || isFull()) zoom.zoomWithWheel(event);
  });
  view.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key in MOVES) zoom.pan(...MOVES[event.key], { relative: true });
    else if (event.key in keys) keys[event.key]();
    else return;
    event.preventDefault();
  });

  // Letting go of the diagram over a box isn't a click on its link.
  let start = [0, 0];
  view.addEventListener(
    "pointerdown",
    ({ clientX, clientY }) => (start = [clientX, clientY]),
    { capture: true },
  );
  view.addEventListener("click", (event) => {
    const moved = Math.hypot(
      event.clientX - start[0],
      event.clientY - start[1],
    );
    if (event.detail && moved > 5) event.preventDefault();
  });

  const controls = document.createElement("div");
  controls.append(
    button(words.enlarge, zoom.zoomIn),
    button(words.shrink, zoom.zoomOut),
    button(words.reset, () => zoom.reset()),
  );
  // An iPhone has no full screen for a page. Two fingers enlarge it there.
  if (document.fullscreenEnabled) {
    controls.append(
      button(words.full, () =>
        isFull() ? document.exitFullscreen() : figure.requestFullscreen(),
      ),
    );
    figure.addEventListener("fullscreenchange", () => {
      zoom.reset({ animate: false });
      zoom.setOptions({ touchAction: isFull() ? "none" : "pan-y" });
    });
  }
  figure.prepend(controls);
}

async function draw(source, number) {
  const figure = document.createElement("figure");
  figure.className = "handbook-diagram";
  const view = document.createElement("div");
  view.tabIndex = 0;
  view.textContent = source.textContent;
  const help = document.createElement("figcaption");
  help.id = `diagram-help-${number}`;
  help.textContent = matchMedia("(pointer: coarse)").matches
    ? words.touch
    : words.help;
  view.setAttribute("aria-describedby", help.id);
  figure.append(view, help);
  source.replaceWith(figure);
  // Mermaid replaces the text by the drawing, and removes what could run in it.
  await mermaid.run({ nodes: [view] });
  titlesToTheLeft(view);
  linksInNewTabs(view);
  addControls(figure, view, view.firstElementChild);
}

document.querySelectorAll("pre.diagram").forEach(draw);
