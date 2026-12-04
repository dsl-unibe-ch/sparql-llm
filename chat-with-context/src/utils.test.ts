import {describe, expect, test} from "vitest";

import {DEFAULT_EDITOR_URL, getEditorUrl, groupByRecency} from "./utils";

describe("query editor link", () => {
  const query = 'SELECT ?s WHERE { ?s ?p "é & #" }';
  const endpoint = "https://ex.org/sparql?graph=a&x=1";

  test("query, endpoint and method are all encoded", () => {
    const url = new URL(getEditorUrl(query, endpoint, "GET", "https://editor.example/matgui/"));
    expect(url.origin + url.pathname).toBe("https://editor.example/matgui/");
    expect(url.searchParams.get("query")).toBe(query);
    expect(url.searchParams.get("endpoint")).toBe(endpoint);
    expect(url.searchParams.get("requestMethod")).toBe("GET");
  });

  test("a path on this site stays relative", () => {
    expect(getEditorUrl("ASK {}", "", "", "/matgui/")).toBe("/matgui/?query=ASK%20%7B%7D");
  });

  test("an editor URL that already has parameters gets the others appended", () => {
    expect(getEditorUrl("ASK {}", "", "POST", "/e?theme=dark")).toBe(
      "/e?theme=dark&requestMethod=POST&query=ASK%20%7B%7D",
    );
    expect(getEditorUrl("ASK {}", "", "", "/e?")).toBe("/e?query=ASK%20%7B%7D");
  });

  test("without an editor URL the SIB editor is used", () => {
    expect(getEditorUrl("ASK {}")).toBe(`${DEFAULT_EDITOR_URL}?query=ASK%20%7B%7D`);
  });
});

describe("sidebar grouping", () => {
  const now = new Date(2026, 8, 14, 18, 0);
  const at = (days: number, hour = 9) => ({updated_at: new Date(2026, 8, 14 - days, hour).toISOString()});

  test("chats fall into today, the previous seven days, and older", () => {
    const groups = groupByRecency([at(0), at(1), at(7), at(8)], now);
    expect(groups.map(g => [g.label, g.items.length])).toEqual([
      ["Today", 1],
      ["Previous 7 days", 2],
      ["Older", 1],
    ]);
  });

  test("empty groups are left out", () => {
    expect(groupByRecency([at(30)], now).map(g => g.label)).toEqual(["Older"]);
    expect(groupByRecency([], now)).toEqual([]);
  });

  test("a chat from just after midnight counts as today", () => {
    expect(groupByRecency([at(0, 0)], now)[0].label).toBe("Today");
  });
});
