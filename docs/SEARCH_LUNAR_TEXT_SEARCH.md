# Lunar dates in text search

The service searches lunar topics and phrases as text. It stores the lunar
period in `SearchState.unapplied_time` and tells the user that no date filter
was applied.

| Input | Behavior |
|---|---|
| `農曆文化研究` (research on lunar-calendar culture) or `國農曆對照表` (Gregorian–lunar calendar conversion table) | Search for the research topic. |
| `農曆三月的交通資料` (transportation data for the third lunar month) | Search for transportation and the original lunar phrase. Leave the date filter unset. |
| Change a 2024 water quality CSV search to a lunar period | Keep water quality and CSV, remove the old dates, and store the unapplied lunar phrase. |
| Follow up with PDF only | Change the format and keep the lunar phrase and notice. |
| Supply a complete Gregorian date or range | Apply the Gregorian condition and clear the lunar phrase and notice. |
| Remove the time constraint or explicitly change the topic | Clear the original lunar period. |

## State and validation

In this example, `交通` means transportation, and `農曆三月` means the third
lunar month.

```json
{
  "topic": "交通",
  "time": null,
  "formats": {"mode": "any", "include": ["CSV"], "exclude": []},
  "unapplied_time": {"calendar": "lunar", "text": "農曆三月"}
}
```

At most one of `time` and `unapplied_time` can be non-null. The lunar phrase
is used for text and semantic retrieval only. It must be a verbatim span of
up to 128 characters from the current or pending query. If the model returns
a Gregorian interval for an explicitly lunar date, the engine rejects the
plan and keeps the original state.

Scope and safety checks run first. When the topic is missing, the engine can
still ask for clarification. Keep the lunar phrase out of the persistent
topic so that a later Gregorian date can replace it cleanly.

Results may be empty or incomplete for the requested lunar period. The
interface continues to show “僅文字搜尋” (Text search only) and the notice that
no date filter was applied, including after format-only follow-ups.

See the [conversation wire types](../search/api/conversation/wire_types.py)
and conversation engine for types and execution rules. When changing this
behavior, check `tests/api/conversation/test_conversation*.py` and run
`bash scripts/test-search-web.sh` to cover false rejections of topics, date replacement,
format follow-ups, and subsequent Gregorian dates.
