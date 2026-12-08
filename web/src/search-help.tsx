import { useLayoutEffect, useRef, useState } from "react";
import type { MouseEvent } from "react";
import { flushSync } from "react-dom";
import type { Access } from "./api";
import searchSymbol from "./assets/search-symbol.svg?no-inline";

const helpPath = "/help";
const mobileHelpQuery = "(max-width: 42rem)";
const chapters = [
  { id: "usage", title: "使用方式" },
  { id: "conditions", title: "條件與格式" },
  { id: "limits", title: "使用限制" },
  { id: "privacy", title: "資料與隱私" },
  { id: "test-records", title: "測試紀錄" },
] as const;
type ChapterId = (typeof chapters)[number]["id"];

function followHere(event: MouseEvent<HTMLAnchorElement>) {
  if (
    event.button ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey
  )
    return false;
  event.preventDefault();
  return true;
}

export function useHelpNavigation() {
  const [showHelp, setShowHelp] = useState(location.pathname === helpPath);
  const searchScroll = useRef(0);
  const helpLink = useRef<HTMLAnchorElement>(null);
  const previousView = useRef(showHelp);
  const searchRestoration = useRef(history.scrollRestoration);

  useLayoutEffect(() => {
    const syncView = () => {
      const nextView = location.pathname === helpPath;
      if (nextView === previousView.current) return;
      if (nextView) searchScroll.current = window.scrollY;
      // Keep the search layout in place when the browser restores its entry.
      flushSync(() => setShowHelp(nextView));
    };
    window.addEventListener("popstate", syncView);
    return () => window.removeEventListener("popstate", syncView);
  }, []);

  useLayoutEffect(() => {
    document.title = showHelp ? "說明 | depositar AI" : "depositar AI";
    if (showHelp) history.scrollRestoration = "manual";
    if (previousView.current && !showHelp) {
      helpLink.current?.focus({ preventScroll: true });
      window.scrollTo(0, searchScroll.current);
    }
    previousView.current = showHelp;
  }, [showHelp]);

  function openHelp(event: MouseEvent<HTMLAnchorElement>) {
    if (!followHere(event)) return;
    searchScroll.current = window.scrollY;
    history.pushState({ fromSearch: true }, "", helpPath);
    setShowHelp(true);
  }

  function returnToSearch(event: MouseEvent<HTMLAnchorElement>) {
    if (!followHere(event)) return;
    if (history.state?.fromSearch === true)
      history.go(-1 - (history.state.chapterSteps ?? 0));
    else {
      history.replaceState(null, "", "/");
      history.scrollRestoration = searchRestoration.current;
      setShowHelp(false);
    }
  }

  return { showHelp, helpPath, helpLink, openHelp, returnToSearch };
}

function currentChapter() {
  return chapters.find(({ id }) => location.hash === `#${id}`)?.id;
}

function guestAllowance(access: Access | null) {
  if (access?.mode !== "anonymous") return null;
  const { turns, window_seconds: seconds } = access.limits;
  if (turns === null || seconds === null) return null;
  const window =
    seconds % 3600 === 0
      ? `${seconds / 3600} 小時`
      : seconds % 60 === 0
        ? `${seconds / 60} 分鐘`
        : `${seconds} 秒`;
  return (
    <p>
      訪客每 {window}最多可搜尋 {turns} 次。
    </p>
  );
}

export function SearchHelp({
  clock,
  access,
  returnToSearch,
}: {
  clock: string;
  access: Access | null;
  returnToSearch: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  const title = useRef<HTMLHeadingElement>(null);
  const sections = useRef<HTMLDivElement>(null);
  const selected = useRef<{ id: ChapterId; scrollY: number } | null>(null);
  const [chapter, setChapter] = useState(
    () => currentChapter() ?? chapters[0].id,
  );

  function scrollToChapter(id: ChapterId) {
    const heading = document.getElementById(id);
    heading?.focus({ preventScroll: true });
    heading?.scrollIntoView();
    selected.current = { id, scrollY: window.scrollY };
    setChapter(id);
  }

  useLayoutEffect(() => {
    const mobile = window.matchMedia(mobileHelpQuery);
    const initialChapter = currentChapter();
    if (initialChapter) {
      if (mobile.matches) scrollToChapter(initialChapter);
      else
        document.getElementById(initialChapter)?.focus({ preventScroll: true });
    } else {
      title.current?.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }

    const syncChapter = () => {
      if (location.pathname !== helpPath) return;
      const id = currentChapter();
      if (mobile.matches && id) scrollToChapter(id);
      else {
        selected.current = null;
        setChapter(id ?? chapters[0].id);
      }
    };
    const updateChapter = () => {
      if (!mobile.matches) return;
      const target = selected.current;
      if (target?.scrollY === window.scrollY) {
        const heading = document.getElementById(target.id);
        const top = heading?.getBoundingClientRect().top;
        if (top !== undefined && top >= 0 && top < window.innerHeight) return;
      }
      selected.current = null;
      const readingLine = Math.min(window.innerHeight / 3, 144);
      let visible: ChapterId = chapters[0].id;
      for (const { id } of chapters) {
        const heading = document.getElementById(id);
        if (heading && heading.getBoundingClientRect().top <= readingLine)
          visible = id;
      }
      if (
        window.scrollY > 0 &&
        Math.ceil(window.scrollY + window.innerHeight) >=
          document.documentElement.scrollHeight
      )
        visible = chapters[chapters.length - 1].id;
      setChapter(visible);
    };
    const observer = new ResizeObserver(updateChapter);
    if (sections.current) observer.observe(sections.current);
    window.addEventListener("scroll", updateChapter, { passive: true });
    window.addEventListener("resize", updateChapter);
    window.addEventListener("popstate", syncChapter);
    mobile.addEventListener("change", syncChapter);
    return () => {
      observer.disconnect();
      window.removeEventListener("scroll", updateChapter);
      window.removeEventListener("resize", updateChapter);
      window.removeEventListener("popstate", syncChapter);
      mobile.removeEventListener("change", syncChapter);
    };
  }, []);

  const content = {
    usage: (
      <>
        <p>AI 摘要上的編號可跳到對應的資料集。</p>
        <p>下載清單包含本輪列出的資料集（含已收合的結果）。</p>
      </>
    ),
    conditions: (
      <>
        <p>
          可追問主題。時間與格式可用文字指定，也可在結果頁工具列調整。發布者、資料類型與語言由工具列設定。
        </p>
        <p>
          地名以文字比對。日期指資料涵蓋的期間。目前不提供附近、距離篩選或檔案內文問答。
        </p>
        <p>
          年份可寫「民國111年」或「西元2022年」。農曆日期僅作文字搜尋，不換算或套用日期篩選。
        </p>
        {clock && <p>本次參考日：{clock}</p>}
      </>
    ),
    limits: (
      <>
        <p>每次搜尋暫存 30 分鐘，最多 20 輪。</p>
        {guestAllowance(access)}
      </>
    ),
    privacy: (
      <>
        <p>資料來源：公開資料集說明，以及已收錄的 CSV 欄位與 PDF 文字節錄。</p>
        <p>不建立永久對話記憶；重新整理或「新搜尋」即可重新開始。</p>
      </>
    ),
    "test-records": (
      <p>
        另行選擇提供的測試紀錄依告知期限保存，可在本次搜尋有效期間撤回；到期或重整後請聯絡維護者。
      </p>
    ),
  };

  return (
    <div className="app-shell">
      <header className="help-header">
        <a
          className="wordmark"
          href="/"
          onClick={returnToSearch}
          aria-label="depositar AI 首頁"
        >
          <img src={searchSymbol} alt="" width="32" height="32" />
          <span>depositar AI</span>
        </a>
        <a className="help-link" href="/" onClick={returnToSearch}>
          <span aria-hidden="true">←</span> 返回搜尋
        </a>
      </header>
      <main className="help-page" aria-labelledby="help-title">
        <h1 id="help-title" tabIndex={-1} ref={title}>
          說明
        </h1>
        <div className="help-layout">
          <nav className="help-nav" aria-label="說明章節">
            {chapters.map(({ id, title }) => (
              <a
                key={id}
                href={`#${id}`}
                aria-current={chapter === id ? "location" : undefined}
                onClick={(event) => {
                  if (!followHere(event)) return;
                  const hash = `#${id}`;
                  if (window.matchMedia(mobileHelpQuery).matches) {
                    history.replaceState(history.state, "", hash);
                    scrollToChapter(id);
                    return;
                  }
                  if (location.hash !== hash) {
                    const state = history.state;
                    // The return link skips all help entries opened from search.
                    history.pushState(
                      {
                        ...state,
                        chapterSteps: (state?.chapterSteps ?? 0) + 1,
                      },
                      "",
                      hash,
                    );
                  }
                  setChapter(id);
                }}
              >
                {title}
              </a>
            ))}
          </nav>
          <div className="help-content" ref={sections}>
            {chapters.map(({ id, title }) => (
              <section
                aria-labelledby={id}
                data-current={chapter === id}
                key={id}
              >
                <h2 id={id} tabIndex={-1}>
                  {title}
                </h2>
                {content[id]}
              </section>
            ))}
          </div>
        </div>
      </main>
    </div>
  );
}
