import { useCallback, useLayoutEffect, useRef, useState } from "react";
import type { MouseEvent } from "react";
import { flushSync } from "react-dom";
import type { Access } from "./api";
import searchSymbol from "./assets/search-symbol.svg?no-inline";

export function BrandMark({
  size = "small",
  nameId,
  onClick,
}: {
  size?: "large" | "small";
  nameId?: string;
  onClick?: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  return (
    <a
      className={`brand-mark ${size === "large" ? "brand-mark-large" : "wordmark"}`}
      href="/"
      aria-label="depositar AI 首頁"
      onClick={onClick}
    >
      <img src={searchSymbol} alt="" width="64" height="64" />
      <span id={nameId}>
        depositar <span className="brand-accent">AI</span>
      </span>
    </a>
  );
}

const helpPath = "/help";
const mobileHelpQuery = "(max-width: 42rem)";
const chapters = [
  { id: "usage", title: "使用方式" },
  { id: "conditions", title: "條件與格式" },
  { id: "limits", title: "使用限制" },
  { id: "privacy", title: "資料與隱私" },
  { id: "test-records", title: "協助改進搜尋" },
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
  const pointerNavigation = useRef(false);

  const focusDestination = useCallback((target: HTMLElement | null) => {
    const fromPointer = pointerNavigation.current;
    pointerNavigation.current = false;
    if (!target) return;
    // Hiding the old view can drop focus before the browser transfers it.
    if (fromPointer) {
      target.classList.add("pointer-navigation-focus");
      target.addEventListener(
        "blur",
        () => target.classList.remove("pointer-navigation-focus"),
        { once: true },
      );
    }
    target.focus({ preventScroll: true });
  }, []);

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
      focusDestination(helpLink.current);
      window.scrollTo(0, searchScroll.current);
    }
    previousView.current = showHelp;
  }, [showHelp, focusDestination]);

  function openHelp(event: MouseEvent<HTMLAnchorElement>) {
    if (!followHere(event)) return;
    pointerNavigation.current = event.detail > 0;
    searchScroll.current = window.scrollY;
    history.pushState({ fromSearch: true }, "", helpPath);
    setShowHelp(true);
  }

  function returnToSearch(event: MouseEvent<HTMLAnchorElement>) {
    if (!followHere(event)) return;
    pointerNavigation.current = event.detail > 0;
    if (history.state?.fromSearch === true)
      history.go(-1 - (history.state.chapterSteps ?? 0));
    else {
      history.replaceState(null, "", "/");
      history.scrollRestoration = searchRestoration.current;
      setShowHelp(false);
    }
  }

  return {
    showHelp,
    helpPath,
    helpLink,
    openHelp,
    returnToSearch,
    focusDestination,
  };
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
  focusDestination,
}: {
  clock: string;
  access: Access | null;
  returnToSearch: (event: MouseEvent<HTMLAnchorElement>) => void;
  focusDestination: (target: HTMLElement | null) => void;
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
  }

  useLayoutEffect(() => {
    const mobile = window.matchMedia(mobileHelpQuery);
    const initialChapter = currentChapter();
    if (initialChapter) {
      if (mobile.matches) scrollToChapter(initialChapter);
      else
        document.getElementById(initialChapter)?.focus({ preventScroll: true });
    } else {
      focusDestination(title.current);
      window.scrollTo(0, 0);
    }

    const syncChapter = () => {
      if (location.pathname !== helpPath) return;
      const id = currentChapter();
      if (mobile.matches && id) scrollToChapter(id);
      else selected.current = null;
      setChapter(id ?? chapters[0].id);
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
  }, [focusDestination]);

  const content = {
    usage: (
      <>
        <p>用平常說話的方式提問。例如「我想找臺灣河川水質的資料」。</p>
        <p>
          搜尋結果會列出 depositar 上的資料集。有 AI
          摘要時，點摘要裡的編號就能跳到下方對應的資料集。
        </p>
        <p>
          {
            "可以接著問「只看 2022 年」來縮小範圍。也可以用結果上方的工具列調整時間、格式、發布者、資料類型和語言。"
          }
        </p>
        <p>
          點資料集的標題就能開啟原始資料頁。按「下載」可把這次找到的清單存成 CSV
          或 JSON，連收起來的結果也會一起下載。
        </p>
      </>
    ),
    conditions: (
      <>
        <p>
          可以在提問時就指定時間和格式，例如「找民國 111 年的河川水質資料，只要
          CSV」。也可以寫「西元 2022 年」，或在工具列選「格式」再選 CSV。
        </p>
        <p>
          {
            "時間是指資料涵蓋的期間，例如水質的觀測時間。網站會用你寫的地名找資料。目前無法搜尋「附近」的資料、依距離篩選，或回答檔案內文的問題。"
          }
        </p>
        <p>
          「農曆正月初一」可以當成關鍵字。網站不會把農曆日期換算成西元日期來篩選。
        </p>
        {clock && <p className="help-note">這次搜尋把 {clock} 當作今天。</p>}
      </>
    ),
    limits: (
      <>
        <p>
          想換個主題時，可以按「新搜尋」。例如查完河川水質後，重新開始找土地利用資料。
        </p>
        <p>
          從第一次提問起，網站會保留這段搜尋 30 分鐘。你最多可以提問 20 次。
        </p>
        {guestAllowance(access)}
      </>
    ),
    privacy: (
      <>
        <p>
          {
            "網站只搜尋 depositar 上公開的資料集說明，以及已收錄的 CSV 欄位和部分 PDF 文字，不會搜尋其他網站。"
          }
        </p>
        <p>
          按「新搜尋」或重新整理頁面就能重新開始。網站在啟用搜尋紀錄時會記錄提問、搜尋判斷、套用條件、結果的順序與相關筆數、處理時間、結果連結點擊與回饋。維護者使用這些紀錄瞭解搜尋結果是否符合需求，並找出需要改善的地方。
        </p>
        <p>
          紀錄使用請求與搜尋對話的識別碼串連同一次搜尋。分析用的提問會遮蔽符合電子郵件、電話及臺灣身分證字號格式的文字。只有在開啟原文紀錄設定時，才會另存提問原文。
        </p>
        <p>搜尋紀錄的保存期限將在維護單位確認政策後公告。</p>
      </>
    ),
    "test-records": (
      <>
        <p>
          {
            "如果搜尋頁有「協助改進搜尋」，你可以在開始前勾選，同意維護者另外保存這次搜尋的測試紀錄。例如網站找錯河川時，維護者可以用測試紀錄查原因。不勾選也能照常搜尋。"
          }
        </p>
        <p>
          {
            "面板會說明測試紀錄的內容和保存期限。這次搜尋還有效時，可以在面板按「撤回並刪除紀錄」來刪除測試紀錄。搜尋到期或重新整理頁面後，你可以提供紀錄編號，請維護者協助刪除這份測試紀錄。"
          }
        </p>
      </>
    ),
  };

  return (
    <div className="app-shell">
      <header className="help-header">
        <BrandMark onClick={returnToSearch} />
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
                    setChapter(id);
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
