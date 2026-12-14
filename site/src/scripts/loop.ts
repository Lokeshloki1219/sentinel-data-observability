// Plays the front page's operating loop (Loop.astro). Timers, not animation events, move the story
// on, so a paused loop stops both, and tests can drive it with a fake clock. The markup already
// holds every frame; this only sets data-state and marks the current step.

// [ms from start, stage state, step number]; the last entry is the end.
const PHASES: [number, string, number][] = [
  [0, "flow", 1],
  [2000, "fault", 2],
  [3600, "card", 3],
  [5600, "preview", 4],
  [7200, "approve", 4],
  [8800, "resolved", 5],
  [10400, "resolved", 5],
];

export function startLoop(root: HTMLElement): () => void {
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const stage = root.querySelector<HTMLElement>("[data-stage]")!;
  const steps = [...root.querySelectorAll("ol.sn-loop > li")];
  const pause = root.querySelector<HTMLButtonElement>("[data-pause]")!;
  const replay = root.querySelector<HTMLButtonElement>("[data-replay]")!;
  const holds = new Set(["offscreen"]); // reasons to stand still: offscreen, hidden, user
  let next = 0; // index of the next phase
  let elapsed = 0; // ms of the story played before `since`
  let since = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let running = false;
  let ended = false;
  let observer: IntersectionObserver | undefined;

  const animations = () => stage.getAnimations({ subtree: true });

  const onVisibility = () => {
    if (document.visibilityState === "hidden") holds.add("hidden");
    else holds.delete("hidden");
    guard(update);
  };
  const onPause = () => {
    if (holds.has("user")) holds.delete("user");
    else holds.add("user");
    pause.setAttribute("aria-pressed", String(holds.has("user")));
    guard(update);
  };
  const onReplay = () => {
    ended = false;
    next = elapsed = 0;
    replay.hidden = true;
    pause.hidden = false;
    pause.focus();
    guard(update);
  };

  // Back to the plain list and the still last frame.
  const stop = () => {
    clearTimeout(timer);
    observer?.disconnect();
    document.removeEventListener("visibilitychange", onVisibility);
    motion.removeEventListener("change", onMotion);
    pause.removeEventListener("click", onPause);
    replay.removeEventListener("click", onReplay);
    animations().forEach((a) => a.cancel());
    delete root.dataset.run;
    delete root.dataset.state;
    steps.forEach((li) => li.removeAttribute("aria-current"));
    pause.hidden = replay.hidden = true;
  };
  function onMotion() {
    if (motion.matches) stop();
  }
  // Any failure leaves the static list and frame, never a half-drawn stage.
  const guard = (fn: () => void) => {
    try {
      fn();
    } catch {
      stop();
    }
  };

  const advance = () => {
    const [at, state, step] = PHASES[next++];
    elapsed = at;
    since = Date.now();
    root.dataset.state = state;
    steps.forEach((li, i) => (i === step - 1 ? li.setAttribute("aria-current", "step") : li.removeAttribute("aria-current")));
    if (next < PHASES.length) return schedule();
    // The end: rest on this frame.
    ended = true;
    running = false;
    animations().forEach((a) => a.pause());
    const refocus = document.activeElement === pause;
    pause.hidden = true;
    replay.hidden = false;
    if (refocus) replay.focus();
  };
  const schedule = () => {
    timer = setTimeout(() => guard(advance), PHASES[next][0] - elapsed);
  };

  // Play while nothing holds it, stand still otherwise.
  const update = () => {
    const go = holds.size === 0 && !ended;
    if (go === running) return;
    running = go;
    if (go) {
      root.dataset.run = "";
      since = Date.now();
      animations().forEach((a) => a.play());
      if (next === 0) advance();
      else schedule();
    } else {
      clearTimeout(timer);
      elapsed += Date.now() - since;
      animations().forEach((a) => a.pause());
    }
  };

  if (motion.matches || !("IntersectionObserver" in window)) return () => {};
  guard(() => {
    root.dataset.state = "flow"; // the first frame, still until it is on screen
    if (document.visibilityState === "hidden") holds.add("hidden");
    pause.hidden = false;
    observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.intersectionRatio >= 0.5) holds.delete("offscreen");
        else holds.add("offscreen");
        guard(update);
      },
      { threshold: [0, 0.5] },
    );
    observer.observe(stage);
    document.addEventListener("visibilitychange", onVisibility);
    motion.addEventListener("change", onMotion);
    pause.addEventListener("click", onPause);
    replay.addEventListener("click", onReplay);
  });
  return stop;
}
