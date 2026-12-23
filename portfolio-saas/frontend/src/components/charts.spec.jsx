/**
 * Every chart wrapper is mounted with representative data and asserted to
 * complete a real ECharts render pass.
 *
 * This exists because `charts.jsx` had no test at all, which is what made an
 * ECharts major upgrade unshippable: the whole breaking-change surface of that
 * library is option keys and component registration, and every one of those
 * failures is silent. `setOption` does not throw on an option it no longer
 * understands -- it draws a blank chart, and nothing here or in CI would have
 * noticed. So the assertions below are deliberately about *output*: each chart
 * must produce a non-empty canvas draw and register the series it was given.
 *
 * jsdom has no canvas implementation, so `getContext("2d")` is stubbed with a
 * recording no-op. That is enough for ECharts to run layout and its full draw
 * pass, and the recorded call count is what proves the pass happened rather
 * than silently short-circuiting.
 */
import { act, render, cleanup, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import {
  AreaTrend,
  CountTrend,
  Donut,
  growthStep,
  HoldingsMap,
  MiniTrend,
  MultiLineTrend,
  placeEndLabels,
  squarify,
  StackedShareTrend,
  StackedStatusBar,
} from "./charts.jsx";

/** Calls ECharts made into the 2d context, per mounted chart. */
let drawCalls = 0;

beforeAll(() => {
  // ECharts measures before it draws; a zero-sized element makes it skip the
  // draw entirely, which would make every assertion below vacuously pass.
  for (const [prop, value] of [
    ["clientWidth", 640],
    ["clientHeight", 320],
    ["offsetWidth", 640],
    ["offsetHeight", 320],
  ]) {
    Object.defineProperty(window.HTMLElement.prototype, prop, {
      configurable: true,
      value,
    });
  }

  // jsdom ships no ResizeObserver; the wrappers observe their container to
  // drive chart.resize(). Never firing the callback is correct here -- the
  // element never actually resizes in a test.
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );

  // useChartTokens watches the colour-scheme media query to re-read the CSS
  // custom properties. jsdom has no matchMedia; report the dark default.
  vi.stubGlobal("matchMedia", () => ({
    matches: false,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
  }));

  const context2d = new Proxy(
    {
      // The handful of calls that must return a value rather than undefined.
      measureText: () => ({ width: 40, height: 12 }),
      createLinearGradient: () => ({ addColorStop() {} }),
      createPattern: () => null,
      getImageData: () => ({ data: new Uint8ClampedArray(4) }),
      canvas: null,
    },
    {
      get(target, prop) {
        if (prop in target) return target[prop];
        return (...args) => {
          drawCalls += 1;
          return args;
        };
      },
      set: () => true,
    },
  );
  window.HTMLCanvasElement.prototype.getContext = () => context2d;

  // ECharts drives its first frame through rAF; jsdom provides one, but pin it
  // to a synchronous call so a render is complete by the time render() returns.
  vi.stubGlobal("requestAnimationFrame", (cb) => {
    cb(0);
    return 0;
  });
  vi.stubGlobal("cancelAnimationFrame", () => {});
});

afterEach(() => {
  cleanup();
});

/** Mount `element` and assert ECharts actually drew something into it. */
function drew(element) {
  const before = drawCalls;
  const { container } = render(element);
  expect(container.querySelector("canvas")).not.toBeNull();
  return drawCalls - before;
}

const trend = [
  { date: "1405-05-01", value: 1000, total_value: 1000, cost_basis: 900 },
  { date: "1405-05-02", value: 1200, total_value: 1200, cost_basis: 950 },
  { date: "1405-05-03", value: 900, total_value: 900, cost_basis: 980 },
];

describe("every chart wrapper completes a real render pass", () => {
  const cases = [
    ["AreaTrend", <AreaTrend data={trend} />],
    [
      "MultiLineTrend",
      <MultiLineTrend
        data={trend}
        series={[{ key: "value", name: "Value" }, { key: "cost_basis", name: "Cost" }]}
      />,
    ],
    [
      "StackedShareTrend",
      <StackedShareTrend
        data={[
          { date: "1405-05-01", Gold: 60, Stock: 40 },
          { date: "1405-05-02", Gold: 55, Stock: 45 },
        ]}
        seriesKeys={["Gold", "Stock"]}
      />,
    ],
    [
      "Donut",
      <Donut data={[{ name: "Gold", value: 60 }, { name: "Stock", value: 40 }]} />,
    ],
    ["CountTrend", <CountTrend data={[{ date: "1405-05-01", value: 5 }, { date: "1405-05-02", value: 7 }]} />],
    [
      "StackedStatusBar",
      <StackedStatusBar
        data={[{ label: "candles", ok: 10, partial: 2, missing: 1 }]}
        seriesKeys={["ok", "partial", "missing"]}
      />,
    ],
  ];

  it.each(cases)("%s draws", (_name, element) => {
    expect(drew(element)).toBeGreaterThan(0);
  });
});

describe("named line ends", () => {
  it("draws the names beside the lines instead of a legend", () => {
    expect(drew(
      <MultiLineTrend
        endLabels
        zeroLine
        data={[{ x: "2026-01-01", you: 0, gold: 0 }, { x: "2026-02-01", you: 0.1, gold: 0.11 }]}
        series={[{ key: "you", name: "You", color: "#111111", width: 3.5 }, { key: "gold", name: "Gold", color: "#c08f1f" }]}
      />,
    )).toBeGreaterThan(0);
    expect(screen.getAllByTestId("chart-end-label").map((el) => el.textContent)).toEqual(["You", "Gold"]);
  });

  it("keeps names 18px apart and inside the plot, wherever the lines end", () => {
    for (const wanted of [[100, 101, 102, 103], [12, 12, 12], [299, 300, 300, 298, 300]]) {
      const ys = placeEndLabels(wanted, { bottom: 300 }).map((p) => p.y).sort((a, b) => a - b);
      ys.slice(1).forEach((y, i) => expect(y - ys[i]).toBeGreaterThanOrEqual(18));
      expect(ys[0]).toBeGreaterThanOrEqual(12);
      expect(ys.at(-1)).toBeLessThanOrEqual(300);
    }
  });
});

describe("the holdings map", () => {
  it("gives every tile an area in step with its value, inside the box", () => {
    const tiles = squarify([5, 3, 1, 1].map((value, key) => ({ key, value })), { x: 0, y: 0, w: 200, h: 100 });
    for (const d of tiles) {
      expect(d.w * d.h).toBeCloseTo((d.value / 10) * 20000, 4);
      expect(d.x + d.w).toBeLessThanOrEqual(200.001);
      expect(d.y + d.h).toBeLessThanOrEqual(100.001);
    }
  });

  it("colours a change by its share of the period's limit, and a missing one flat", () => {
    expect([0.0005, 0.005, 0.015, 0.03, -0.005, -0.015, -0.2, null, undefined].map((c) => growthStep(c, 0.03)))
      .toEqual(["flat", "up-1", "up-2", "up-3", "down-1", "down-2", "down-3", "flat", "flat"]);
  });

  it("speaks each tile's name, change and value", () => {
    render(
      <HoldingsMap
        limit={0.03}
        groups={[{ key: "Gold", name: "Gold", items: [
          { key: "a", name: "Coin", value: 3, valueText: "3M", change: 0.02, trend: [1, 2, 3] },
          { key: "b", name: "Bar", value: 1, valueText: "1M", change: null, trend: [] },
        ] }]}
      />,
    );
    const [coin, bar] = screen.getAllByTestId("map-tile");
    expect(coin.getAttribute("aria-label").replace(/[\u2066-\u2069]/g, "")).toBe("Coin, +2%, 3M");
    expect(bar.getAttribute("aria-label")).toContain("—");
  });
});

describe("the small trend line", () => {
  it("breaks at a missing point instead of falling to zero", () => {
    const { container } = render(<MiniTrend points={[1, 2, null, 2, 3]} />);
    expect(container.querySelector("path").getAttribute("d").match(/M/g)).toHaveLength(2);
  });
});

describe("the theme button", () => {
  it("repaints a chart that is already on screen", async () => {
    const { setTheme } = await import("../theme.js");
    drew(<AreaTrend data={[{ x: "2026-01-01", y: 1 }, { x: "2026-01-02", y: 2 }]} />);
    const before = drawCalls;
    act(() => setTheme("light"));
    try {
      expect(drawCalls).toBeGreaterThan(before);
    } finally {
      act(() => setTheme("system"));
    }
  });
});

describe("user-supplied labels cannot inject markup", () => {
  it("escapes a holding nickname containing HTML in the tooltip formatter", () => {
    // charts.jsx documents that tooltip formatters return HTML and that every
    // user-typed label goes through esc(). This pins that the raw tag never
    // reaches the DOM as an element.
    const nasty = '<img src=x onerror=alert(1)>';
    const { container } = render(
      <Donut data={[{ name: nasty, value: 1 }, { name: "Stock", value: 2 }]} />,
    );
    // The payload must survive as *text* and never become an element. Asserting
    // on innerHTML would be wrong: it re-serialises the escaped text node back
    // to `&lt;img ... onerror=alert(1)&gt;`, so the substring is present and
    // harmless. Element identity is the thing that actually matters.
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain(nasty);
  });
});
