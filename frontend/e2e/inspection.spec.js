// El recorrido que da sentido a CheckIt, con la app compilada y un Django de verdad: el
// administrador la crea, el operario la hace con el móvil, y el acta y la foto se comprueban
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { devices, expect, test } from "@playwright/test";
import { PYTHON } from "./python.js";

const PASSWORD = "e2e-Clave-2026!";
const here = (path) => fileURLToPath(new URL(path, import.meta.url));
const picture = readFileSync(here("./fixtures/horno.jpg"));
// Tras el final del JPEG se puede añadir algo: misma imagen, otra huella
const photo = (tail) => ({
  name: "horno.jpg",
  mimeType: "image/jpeg",
  buffer: Buffer.concat([picture, Buffer.from(tail)]),
});

// Página en su propio navegador limpio, que apunta los errores que nadie espera
async function openPage(browser, problems, options = {}) {
  const context = await browser.newContext(options);
  const page = await context.newPage();
  page.on("pageerror", (error) => problems.push(`error en la página: ${error.message}`));
  page.on("console", (message) => {
    if (/Content Security Policy|Permissions policy/i.test(message.text())) problems.push(message.text());
  });
  page.on("response", (response) => {
    if (response.status() >= 500) problems.push(`${response.status()} en ${response.url()}`);
  });
  return page;
}

async function logIn(page, username) {
  await page.goto("/login");
  await page.getByLabel("Usuario").fill(username);
  await page.getByLabel("Contraseña").fill(PASSWORD);
  await page.getByRole("button", { name: "Entrar" }).click();
}

async function verify(page, key, file) {
  await page.goto("/verificar");
  await page.getByLabel("Foto").setInputFiles(file);
  await page.getByLabel("Clave de verificación").fill(key);
  await page.getByRole("button", { name: "Comprobar" }).click();
}

test("una inspección, desde que se crea hasta que se verifica una de sus fotos", async ({ browser }, testInfo) => {
  const problems = [];
  const original = photo(`${testInfo.repeatEachIndex}-${Date.now()}`);
  const admin = await openPage(browser, problems);
  let id;
  let key;

  await test.step("el administrador la crea y se la asigna al operario", async () => {
    await logIn(admin, "e2e_admin");
    await admin.getByRole("button", { name: "Nueva inspección" }).click();
    await admin.getByLabel("Propiedad").selectOption({ label: "Apartamento E2E" });
    await admin.getByLabel("Operario").selectOption({ label: "Operario E2E" });
    const created = admin.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/inspecciones/"));
    await admin.getByRole("button", { name: "Crear inspección" }).click();
    ({ id } = await (await created).json());
    await expect(admin.getByRole("button", { name: `Editar la inspección ${id}`, exact: true })).toBeVisible();
  });

  await test.step("el operario la hace con el móvil", async () => {
    const mobile = await openPage(browser, problems, { ...devices["Pixel 7"] });
    await logIn(mobile, "e2e_operario");
    await mobile.getByRole("button", { name: new RegExp(`#${id} `) }).click();
    await mobile.getByRole("button", { name: /^Cocina/ }).click();
    await mobile.getByRole("button", { name: /OK — Encimera/ }).click();
    await mobile.getByRole("button", { name: /Daño — Horno/ }).click();
    await expect(mobile.getByText("Falta una foto del daño.")).toBeVisible();

    // Sin la foto obligatoria no se puede cerrar
    await mobile.getByRole("button", { name: "Volver a estancias" }).click();
    await mobile.getByRole("button", { name: "Finalizar inspección" }).click();
    await expect(mobile.getByRole("alert").filter({ hasText: "Faltan puntos del checklist" })).toBeVisible();

    await mobile.getByRole("button", { name: /^Cocina/ }).click();
    const chooser = mobile.waitForEvent("filechooser");
    await mobile.getByRole("button", { name: "Añadir foto a Horno" }).click();
    await (await chooser).setFiles(original);
    await expect(mobile.getByText("1 foto subida.")).toBeVisible();

    await mobile.getByRole("button", { name: "Volver a estancias" }).click();
    mobile.once("dialog", (dialog) => dialog.accept());
    await mobile.getByRole("button", { name: "Finalizar inspección" }).click();
    await expect(mobile.getByText(`Inspección finalizada: Apartamento E2E (#${id}).`)).toBeVisible();
    await mobile.context().close();
  });

  await test.step("el administrador descarga el acta firmada", async () => {
    await admin.reload();
    const download = admin.waitForEvent("download");
    await admin.getByRole("button", { name: `Descargar PDF de la inspección ${id}`, exact: true }).click();
    const path = await (await download).path();
    const report = JSON.parse(execFileSync(PYTHON, ["-W", "ignore", here("./backend/read_report.py"), path]).toString());
    expect(report.signatures).toEqual([{ intact: true, valid: true }]);
    expect(report.keys).toHaveLength(1);
    [key] = report.keys;
  });

  await test.step("cualquiera comprueba la foto con la clave del acta", async () => {
    const visitor = await openPage(browser, problems);
    await verify(visitor, key, original);
    await expect(visitor.getByText("La foto está incluida en este manifiesto.")).toBeVisible();
    await expect(visitor.getByText("La huella del sello coincide con esta raíz")).toBeVisible();

    // La misma imagen con un byte distinto ya no es la prueba
    await verify(visitor, key, photo("otra"));
    await expect(visitor.getByText("Con esta clave no hay prueba de esta foto.")).toBeVisible();
    await visitor.context().close();
  });

  expect(problems).toEqual([]);
  await admin.context().close();
});
