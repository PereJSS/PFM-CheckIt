// @vitest-environment jsdom
import { cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAutoRefresh } from "../useAutoRefresh";

const EVERY = 15000;
// El plazo más largo posible, con su variación al azar
const LONGEST = EVERY * 1.2;

let visibility;
const setVisibility = (value) => {
  visibility = value;
  document.dispatchEvent(new Event("visibilitychange"));
};
const wait = (ms) => vi.advanceTimersByTimeAsync(ms);

beforeEach(() => {
  vi.useFakeTimers();
  visibility = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const start = (refresh) => renderHook(() => useAutoRefresh(refresh, EVERY));

describe("useAutoRefresh", () => {
  it("repite la consulta mientras la pestaña está a la vista, no al montar", async () => {
    const refresh = vi.fn().mockResolvedValue();
    start(refresh);
    expect(refresh).not.toHaveBeenCalled();
    await wait(LONGEST);
    expect(refresh).toHaveBeenCalledTimes(1);
    await wait(LONGEST);
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("con la pestaña oculta no pregunta, y al volver lo hace una sola vez", async () => {
    const refresh = vi.fn().mockResolvedValue();
    start(refresh);
    setVisibility("hidden");
    window.dispatchEvent(new Event("focus"));
    await wait(EVERY * 10);
    expect(refresh).not.toHaveBeenCalled();
    // El navegador lanza los dos eventos al volver
    setVisibility("visible");
    window.dispatchEvent(new Event("focus"));
    expect(refresh).toHaveBeenCalledTimes(1);
    await wait(LONGEST);
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("si nace oculta, espera a que se vea", async () => {
    visibility = "hidden";
    const refresh = vi.fn().mockResolvedValue();
    start(refresh);
    await wait(EVERY * 3);
    expect(refresh).not.toHaveBeenCalled();
    setVisibility("visible");
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("no lanza otra hasta que acaba la anterior, y cuenta el plazo desde ahí", async () => {
    let finish;
    const refresh = vi.fn(() => new Promise((resolve) => (finish = resolve)));
    start(refresh);
    await wait(LONGEST);
    await wait(EVERY * 5);
    window.dispatchEvent(new Event("focus"));
    expect(refresh).toHaveBeenCalledTimes(1);
    finish();
    await wait(EVERY * 0.7);
    expect(refresh).toHaveBeenCalledTimes(1);
    await wait(EVERY * 0.5);
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("preguntar antes de tiempo sustituye a la que estaba programada", async () => {
    vi.spyOn(Math, "random").mockReturnValue(0.5); // plazo exacto
    const refresh = vi.fn().mockResolvedValue();
    start(refresh);
    await wait(10000);
    window.dispatchEvent(new Event("focus"));
    await wait(EVERY - 1);
    expect(refresh).toHaveBeenCalledTimes(1);
    await wait(1);
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("si se oculta con una consulta en marcha, no pregunta otra vez hasta volver", async () => {
    let finish;
    const refresh = vi.fn(() => new Promise((resolve) => (finish = resolve)));
    start(refresh);
    await wait(LONGEST);
    setVisibility("hidden");
    finish();
    await wait(EVERY * 5);
    expect(refresh).toHaveBeenCalledTimes(1);
    setVisibility("visible");
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("al volver con una consulta de antes en marcha, lanza otra en cuanto acaba, y solo una", async () => {
    const pending = [];
    const refresh = vi.fn(() => new Promise((resolve, reject) => pending.push({ resolve, reject })));
    start(refresh);
    await wait(LONGEST);
    setVisibility("hidden");
    setVisibility("visible");
    window.dispatchEvent(new Event("focus"));
    expect(refresh).toHaveBeenCalledTimes(1);
    pending[0].reject(new Error("colgada"));
    await wait(0);
    expect(refresh).toHaveBeenCalledTimes(2);
    pending[1].resolve();
    await wait(EVERY * 0.7);
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("un fallo no detiene las siguientes", async () => {
    const refresh = vi.fn().mockRejectedValue(new Error("sin red"));
    start(refresh);
    await wait(LONGEST);
    await wait(LONGEST);
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("el plazo varía entre el 80 y el 120 %", async () => {
    const random = vi.spyOn(Math, "random").mockReturnValue(0);
    const early = vi.fn().mockResolvedValue();
    const { unmount } = start(early);
    await wait(EVERY * 0.8 - 1);
    expect(early).not.toHaveBeenCalled();
    await wait(1);
    expect(early).toHaveBeenCalledTimes(1);
    unmount();
    random.mockReturnValue(0.999999);
    const late = vi.fn().mockResolvedValue();
    start(late);
    await wait(EVERY * 1.2 - 1);
    expect(late).not.toHaveBeenCalled();
    await wait(1);
    expect(late).toHaveBeenCalledTimes(1);
  });

  it("al salir del panel en reposo, ni el plazo ni los eventos preguntan", async () => {
    const refresh = vi.fn().mockResolvedValue();
    const { unmount } = start(refresh);
    unmount();
    await wait(EVERY * 3);
    expect(refresh).not.toHaveBeenCalled();
    window.dispatchEvent(new Event("focus"));
    await wait(0);
    setVisibility("visible");
    await wait(0);
    expect(refresh).not.toHaveBeenCalled();
  });

  it("al salir del panel con una consulta en marcha, no lanza más", async () => {
    let finish;
    const refresh = vi.fn(() => new Promise((resolve) => (finish = resolve)));
    const { unmount } = start(refresh);
    await wait(LONGEST);
    unmount();
    finish();
    await wait(0);
    window.dispatchEvent(new Event("focus"));
    setVisibility("visible");
    await wait(EVERY * 3);
    expect(refresh).toHaveBeenCalledTimes(1);
  });
});
