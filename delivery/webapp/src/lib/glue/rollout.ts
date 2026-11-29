import "server-only";

/** Enable the version UI only after the contract migration has run. */
export function isGlueVersionUiEnabled(): boolean {
  return process.env.SOW_GLUE_VERSION_UI_ENABLED === "1";
}
