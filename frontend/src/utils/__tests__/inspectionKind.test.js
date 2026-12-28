import { describe, expect, it } from "vitest";
import { baselineCandidates, kindLabel } from "../inspectionKind";

describe("kindLabel", () => {
  it.each([
    ["CHECK_IN", "Entrada"], ["CHECK_OUT", "Salida"],
    [null, null], [undefined, null], ["", null], ["OTRO", null], ["toString", null],
  ])("%s → %s", (kind, label) => expect(kindLabel(kind)).toBe(label));
});

describe("baselineCandidates", () => {
  const INSPECTIONS = [
    { id: 4, propiedad: 1, estado: "COMPLETADA" },
    { id: 9, propiedad: 1, estado: "COMPLETADA" },
    { id: 10, propiedad: 1, estado: "EN_PROGRESO" },
    { id: 11, propiedad: 2, estado: "COMPLETADA" },
  ];
  const ids = (...args) => baselineCandidates(INSPECTIONS, ...args).map((i) => i.id);

  it("solo las completadas de la propiedad, la más reciente primero", () => {
    expect(ids(1)).toEqual([9, 4]);
    expect(ids(3)).toEqual([]);
  });
  it("para una que ya existe, solo las anteriores a ella", () => {
    expect(ids(1, 9)).toEqual([4]);
  });
  it("no reordena la lista recibida", () => {
    ids(1);
    expect(INSPECTIONS[0].id).toBe(4);
  });
});
