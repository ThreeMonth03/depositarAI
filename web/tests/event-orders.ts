import type { Access, Reply, TraceStatus } from "../src/api/endpoints";
import type { PublicSession } from "../src/generated/public-types";

type CopyOfPage = Window & typeof globalThis;
type Answer = [status: number, body?: unknown, headers?: HeadersInit];
type Step = [words: string, happen: () => unknown];
type Search = {
  id: number;
  version: number;
  until: number;
  running?: string;
  answers: Map<string, Reply>;
  ended?: boolean;
};
type Request = {
  name: string;
  search?: Search;
  attempt?: string;
  answer: () => Answer;
  resolve: (...answer: Answer) => void;
  lose: () => void;
};
type Options = {
  html: string;
  access: Access;
  session: PublicSession;
  reply: Reply;
  trace: TraceStatus;
  /** Whether the first question has its answer before the first step. */
  answered: boolean;
  /** The steps to try, by their words. */
  steps: RegExp;
  length: number;
};

/**
 * Try every order of what the visitor, the website and the time can do, up to
 * `length` steps, each in a new copy of the real page. After each step, a
 * question without an answer must be on the page. Return the shortest order
 * that breaks a promise of the page, in words that a person can repeat.
 *
 * It runs in the browser, so it can't use anything from outside itself.
 */
export async function tryOrders(options: Options) {
  const start = Date.now();
  const { session, reply, trace } = options;
  const lifetime = session.expires_in * 1000;
  const channel = new MessageChannel();
  const settled = () =>
    new Promise((done) => {
      channel.port1.onmessage = done;
      channel.port2.postMessage(null);
    });

  /** One copy of the page, with its own website, clock and storage. */
  function visit() {
    let now = start;
    let page: CopyOfPage;
    let frame: HTMLIFrameElement;
    let requests: Request[] = [];
    let tasks: (() => void)[] = [];
    let intervals = new Map<number, () => void>();
    let timers = new Map<number, { at: number; run: () => void }>();
    let nextId = 0;
    let asked = 0;
    let presses = 0;
    let fault = "";
    const searches: Search[] = [];
    const happened = new Set<string>();
    // The questions that have to be on the page, and whether they were sent.
    const unanswered = new Map<string, boolean>();
    const stores = { sessionStorage: store(), localStorage: store() };

    function store() {
      const values = new Map<string, string>();
      return {
        getItem: (key: string) => values.get(key) ?? null,
        setItem: (key: string, value: string) => values.set(key, value),
        removeItem: (key: string) => values.delete(key),
      };
    }

    // ---- The website -------------------------------------------------------

    const refuse = (status: number, code: string): Answer => [
      status,
      { error: { code } },
      { "Retry-After": "5" },
    ];
    const ended = refuse(410, "session_expired");
    const isOpen = (search?: Search): search is Search =>
      !!search && !search.ended && now < search.until;

    function openSearch(): Answer {
      const id = searches.length + 1;
      const until = now + lifetime;
      searches.push({ id, version: 0, until, answers: new Map() });
      return [200, { ...session, token: `search-${id}`, trace }];
    }

    /** Answer a question, also if the page gave it up in the meantime. */
    function finish({ search, attempt, name }: Request) {
      if (!attempt || !isOpen(search) || search.running !== attempt) return;
      search.running = undefined;
      search.version++;
      const text = `Answer to ${name}, search ${search.id}.`;
      search.answers.set(attempt, {
        ...reply,
        version: search.version,
        result: { ...reply.result, message: { text } },
        search_versions: [1],
      });
    }

    function receiveQuestion(request: Request, version: number, query: string) {
      const { search, attempt } = request;
      request.name = `“${query}”`;
      check(
        !search?.running,
        "The page sent two questions of a search at once.",
      );
      check(isOpen(search), "The page sent a question to an ended search.");
      const isNext = isOpen(search) && search.version === version;
      if (isNext) search.running = attempt;
      request.answer = () => {
        if (!isOpen(search)) return ended;
        if (!isNext) return refuse(409, "session_changed");
        finish(request);
        return [200, search.answers.get(attempt!)];
      };
    }

    function readAnswer(request: Request, version: number): Answer {
      const { search, attempt } = request;
      if (!isOpen(search)) return ended;
      const answer = search.answers.get(attempt!);
      if (answer) return [200, answer];
      if (search.running === attempt) return refuse(429, "busy");
      if (search.version !== version) return refuse(409, "session_changed");
      return [204, null, { "X-Search-Turn-Status": "not_admitted" }];
    }

    function readSearch(search?: Search): Answer {
      if (!isOpen(search)) return ended;
      const { version, until } = search;
      if (!version) return [200, { trace }];
      const resume = {
        version,
        expires_in: (until - now) / 1000,
        max_turns: session.max_turns,
        searches: [{ version: 1, state: reply.result.state }],
      };
      return [200, { trace, resume }];
    }

    function endSearch(search?: Search): Answer {
      const answer: Answer = isOpen(search) ? [204] : ended;
      if (search) search.ended = true;
      return answer;
    }

    function receive(request: Request, path: string, init: RequestInit) {
      const headers = init.headers as Record<string, string>;
      const number = Number(headers.Authorization?.split("-").at(-1));
      const search = searches[number - 1];
      const [attempt, version] = (headers["X-Search-Turn"] ?? "")
        .split(":")
        .reverse();
      Object.assign(request, { search, attempt });
      if (path === "/api/access") {
        request.name = "the check who may search";
        request.answer = () => [200, options.access];
      } else if (path === "/api/turn") {
        const { query } = JSON.parse(String(init.body));
        receiveQuestion(request, Number(version), query);
      } else if (init.method === "POST") {
        request.name = "the request for a search";
        request.answer = openSearch;
      } else if (init.method === "DELETE") {
        request.name = "the request to delete the search";
        request.answer = () => endSearch(search);
      } else if (attempt) {
        request.name = "the look for the answer";
        request.answer = () => readAnswer(request, Number(version));
      } else {
        request.name = "the look for the search";
        request.answer = () => readSearch(search);
      }
    }

    function fetch(path: string, init: RequestInit) {
      return new page.Promise((resolve, reject) => {
        const request = {
          resolve(status: number, body: unknown = null, headers = {}) {
            close();
            const text = JSON.stringify(body);
            resolve({
              ok: status < 400,
              status,
              headers: new Headers(headers),
              json: async () => page.JSON.parse(text),
            });
          },
          lose() {
            close();
            reject(new page.TypeError("Failed to fetch"));
          },
        } as Request;
        const close = () => {
          requests = requests.filter((other) => other !== request);
        };
        receive(request, path, init);
        requests.push(request);
        init.signal!.addEventListener("abort", () => {
          if (!requests.includes(request)) return;
          finish(request);
          close();
          reject(init.signal!.reason);
        });
      });
    }

    // ---- The copy of the page ----------------------------------------------

    function setTimer(run: () => void, delay = 0) {
      timers.set(++nextId, { at: now + Math.max(delay, 0), run });
      return nextId;
    }

    /** Give the page this clock and this website instead of the real ones. */
    function replaceOutside(navigation: "navigate" | "reload") {
      Object.assign(page, {
        fetch,
        setTimeout: setTimer,
        clearTimeout: (id: number) => timers.delete(id),
        setInterval(run: () => void) {
          intervals.set(++nextId, run);
          return nextId;
        },
        clearInterval: (id: number) => intervals.delete(id),
        requestAnimationFrame: (run: () => void) => setTimer(run),
        requestIdleCallback() {},
        // React asks for its next turn with a message to itself.
        MessageChannel: class {
          port1 = { onmessage() {} };
          port2 = {
            postMessage: () => tasks.push(() => this.port1.onmessage()),
          };
        },
      });
      for (const [name, value] of Object.entries(stores))
        Object.defineProperty(page, name, { value });
      page.Date.now = () => now;
      page.Math.random = () => 0;
      page.performance.now = () => now - start;
      const entry = page.PerformanceNavigationTiming.prototype;
      page.performance.getEntriesByType = () => [
        Object.create(entry, { type: { value: navigation } }),
      ];
      page.AbortSignal.timeout = (delay) => {
        const controller = new page.AbortController();
        setTimer(() => {
          controller.abort(new page.DOMException("", "TimeoutError"));
        }, delay);
        return controller.signal;
      };
    }

    async function load(navigation: "navigate" | "reload") {
      frame = document.body.appendChild(document.createElement("iframe"));
      page = frame.contentWindow as CopyOfPage;
      replaceOutside(navigation);
      const loaded = new Promise((done) => (frame.onload = done));
      page.document.open();
      page.document.write(options.html);
      page.document.close();
      await loaded;
      while (!page.document.querySelector("textarea")) await runTasks();
      await runTasks();
    }

    function leave() {
      for (const request of requests) finish(request);
      frame.remove();
      requests = [];
      tasks = [];
      timers = new Map();
      intervals = new Map();
    }

    async function runTasks() {
      do {
        tasks.shift()?.();
        await settled();
      } while (tasks.length);
    }

    const nextTimer = () =>
      [...timers].sort(([, a], [, b]) => a.at - b.at).at(0);
    const isSoon = () => (nextTimer()?.[1].at ?? Infinity) - now < 60_000;

    function wait() {
      const [id, { at, run }] = nextTimer()!;
      timers.delete(id);
      now = Math.max(now, at);
      run();
      for (const tick of intervals.values()) tick();
    }

    // ---- What the page promises --------------------------------------------

    const box = () => page.document.querySelector("textarea")!;
    const main = () => page.document.querySelector("main")!;
    const isWaiting = () => !!main().querySelector(".search-progress");

    /** Remember the first fault. */
    function check(isRight: boolean, words: string) {
      if (!isRight) fault ||= words;
    }

    function look() {
      const text = main().textContent + "\n" + box().value;
      for (const [, question, id] of text.matchAll(
        /Answer to “([^”]*)”, search (\d)/g,
      )) {
        unanswered.delete(question);
        check(
          !searches[Number(id) - 1].ended,
          "An ended search has an answer.",
        );
      }
      for (const question of unanswered.keys())
        check(
          text.includes(question),
          `“${question}” has no answer, and the page lost it.`,
        );
      const total = searches.reduce(
        (sum, { answers }) => sum + answers.size,
        0,
      );
      check(total <= presses, "The page sent a question by itself.");
      check(
        !isWaiting() || !box().disabled,
        "Nobody can write the next question in the meantime.",
      );
    }

    /** Let everything end well that has begun. */
    async function finishAll() {
      for (let n = 0; !fault && (requests.length || isSoon()); n++) {
        check(n < 100, "The page never comes to rest.");
        const [request] = requests;
        if (request) request.resolve(...request.answer());
        else wait();
        await runTasks();
        look();
      }
      check(
        !isWaiting(),
        "The page waits, although nothing can come any more.",
      );
      check(
        !box().disabled || pressing().length > 0,
        "Nobody can go on from here.",
      );
    }

    // ---- What can happen ---------------------------------------------------

    const submit = () =>
      main().querySelector<HTMLButtonElement>(".composer button")!;

    function press(button: HTMLButtonElement) {
      presses++;
      button.click();
    }

    function write() {
      const field = box();
      unanswered.delete(field.value);
      const text = `question ${++asked}`;
      unanswered.set(text, false);
      Reflect.set(page.HTMLTextAreaElement.prototype, "value", text, field);
      field.dispatchEvent(new page.Event("input", { bubbles: true }));
    }

    function send() {
      // A new question takes the place of the one before it.
      for (const [question, wasSent] of unanswered)
        if (wasSent) unanswered.delete(question);
      unanswered.set(box().value, true);
      press(submit());
    }

    async function ask() {
      write();
      await runTasks();
      send();
    }

    function writing(): Step[] {
      const steps: Step[] = [];
      const next = `“question ${asked + 1}”`;
      if (!box().disabled && asked < 3) {
        steps.push([`Write ${next}.`, write]);
        if (!isWaiting()) steps.push([`Ask ${next}.`, ask]);
      }
      if (!submit().disabled) steps.push([`Send “${box().value}”.`, send]);
      return steps;
    }

    function pressing(): Step[] {
      const buttons = page.document.querySelectorAll<HTMLButtonElement>(
        ":is(.reset, .switch-question, .notice-actions button, .search-progress button):enabled",
      );
      return Array.from(buttons, (button) => {
        const name = Array.from(button.childNodes, (node) =>
          node.textContent!.trim(),
        ).join(" ");
        return [
          `Press “${name}”.`,
          () => {
            if (button.className === "reset") unanswered.clear();
            press(button);
          },
        ];
      });
    }

    function answering(): Step[] {
      const [first, second] = requests;
      if (!first) return isSoon() ? [["Wait a moment.", wait]] : [];
      const { name, search } = first;
      const steps: Step[] = [
        [
          `The website answers ${name}.`,
          () => first.resolve(...first.answer()),
        ],
        [
          `The website answers ${name}, but the connection drops.`,
          () => {
            first.answer();
            first.lose();
          },
        ],
      ];
      if (second)
        steps.push([
          `The website answers ${second.name} first.`,
          () => second.resolve(...second.answer()),
        ]);
      if (!name.startsWith("“")) return steps;
      const unread = (action: () => void) => () => {
        search!.running = undefined;
        action();
      };
      return [
        ...steps,
        [`${name} doesn't arrive.`, unread(first.lose)],
        [
          `The website is broken and refuses ${name}.`,
          unread(() => first.resolve(...refuse(503, "upstream_unavailable"))),
        ],
        [
          `The website is crowded and refuses ${name}.`,
          unread(() => first.resolve(...refuse(429, "rate_limited"))),
        ],
      ];
    }

    function surroundings(): Step[] {
      const steps: Step[] = [];
      const search = searches.at(-1);
      if (!search) return steps;
      steps.push([
        "The computer sleeps for half an hour.",
        () => (now += lifetime),
      ]);
      steps.push([
        "Reload the page.",
        () => {
          // The browser empties the box, and the website keeps no question.
          unanswered.clear();
          leave();
          return load("reload");
        },
      ]);
      if (!search.running)
        steps.push([
          "Another tab asks in this search.",
          () => search.version++,
        ]);
      // Each of these once, or the orders never end.
      return steps
        .filter(([words]) => !happened.has(words))
        .map(([words, happen]) => [
          words,
          () => {
            happened.add(words);
            return happen();
          },
        ]);
    }

    function possible() {
      return [
        ...writing(),
        ...pressing(),
        ...answering(),
        ...surroundings(),
      ].filter(([words]) => options.steps.test(words));
    }

    return {
      leave,
      finishAll,
      async begin() {
        await load("navigate");
        await finishAll();
        if (!options.answered) return;
        await ask();
        await finishAll();
      },
      async take(words: string) {
        const [, happen] = possible().find(([other]) => other === words)!;
        await happen();
        await runTasks();
        look();
      },
      words: () => possible().map(([words]) => words),
      fault: () => fault,
      /** Two orders that lead to the same state have the same future. */
      state: () =>
        JSON.stringify([
          main().innerHTML,
          box().value,
          box().disabled,
          [...unanswered, ...happened],
          [asked, now],
          requests.map(({ name }) => name),
          Array.from(timers.values(), ({ at }) => at),
          searches.map(({ version, running, ended: isEnded }) => [
            version,
            !!running,
            isEnded,
          ]),
        ]),
    };
  }

  const states = new Set<string>();
  const orders: string[][] = [[]];
  for (const order of orders) {
    const told = options.answered ? ["Ask “question 1”, and wait."] : [];
    told.push(...order);
    const copy = visit();
    await copy.begin();
    for (const words of order) await copy.take(words);
    const state = copy.state();
    if (!copy.fault() && !states.has(state)) {
      states.add(state);
      if (order.length < options.length)
        orders.push(...copy.words().map((words) => [...order, words]));
      told.push("Wait until everything has its answer.");
      await copy.finishAll();
    }
    const fault = copy.fault();
    copy.leave();
    if (fault) return { orders: orders.length, fault: [...told, fault] };
  }
  return { orders: orders.length, fault: [] };
}
