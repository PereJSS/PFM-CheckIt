import { afterEach, describe, expect, it, vi } from "vitest";
import { crearMiniatura, medidasMiniatura } from "../miniatura";

// La miniatura solo es para la interfaz: el original se sube y se sella tal cual

describe("medidasMiniatura", () => {
  it("encaja el lado mayor en el máximo y mantiene la proporción", () => {
    expect(medidasMiniatura(4000, 3000, 320)).toEqual({ ancho: 320, alto: 240 });
    expect(medidasMiniatura(3000, 4000, 320)).toEqual({ ancho: 240, alto: 320 });
  });

  it("no agranda una imagen más pequeña que el máximo", () => {
    expect(medidasMiniatura(200, 100, 320)).toEqual({ ancho: 200, alto: 100 });
  });

  it("nunca baja de 1 px", () => {
    expect(medidasMiniatura(10000, 1, 320)).toEqual({ ancho: 320, alto: 1 });
  });
});

describe("crearMiniatura", () => {
  const dibujos = [];
  const lienzos = [];
  class LienzoFalso {
    constructor(ancho, alto) {
      this.width = ancho;
      this.height = alto;
      lienzos.push(this);
    }
    getContext() {
      return { drawImage: (...args) => dibujos.push(args) };
    }
    async convertToBlob(opciones) {
      return new Blob(["mini"], { type: opciones.type });
    }
  }

  afterEach(() => {
    vi.unstubAllGlobals();
    dibujos.length = 0;
    lienzos.length = 0;
  });

  it("dibuja la foto reducida y devuelve una JPEG", async () => {
    const bitmap = { width: 4000, height: 3000, close: vi.fn() };
    const crear = vi.fn().mockResolvedValue(bitmap);
    vi.stubGlobal("createImageBitmap", crear);
    vi.stubGlobal("OffscreenCanvas", LienzoFalso);

    const foto = new Blob(["original"], { type: "image/jpeg" });
    const mini = await crearMiniatura(foto);

    expect(crear).toHaveBeenCalledWith(foto);
    expect(lienzos[0]).toMatchObject({ width: 320, height: 240 });
    expect(dibujos[0]).toEqual([bitmap, 0, 0, 320, 240]);
    expect(mini.type).toBe("image/jpeg");
    // Libera la imagen decodificada: con ráfagas de 40 fotos, la memoria importa
    expect(bitmap.close).toHaveBeenCalled();
  });

  it("libera la imagen aunque falle el dibujo", async () => {
    const bitmap = { width: 10, height: 10, close: vi.fn() };
    vi.stubGlobal("createImageBitmap", vi.fn().mockResolvedValue(bitmap));
    vi.stubGlobal(
      "OffscreenCanvas",
      class {
        getContext() {
          return null;
        }
      },
    );
    await expect(crearMiniatura(new Blob(["x"]))).rejects.toThrow();
    expect(bitmap.close).toHaveBeenCalled();
  });

  it("sin createImageBitmap falla (quien llama pone un icono)", async () => {
    vi.stubGlobal("createImageBitmap", undefined);
    await expect(crearMiniatura(new Blob(["x"]))).rejects.toThrow();
  });
});
