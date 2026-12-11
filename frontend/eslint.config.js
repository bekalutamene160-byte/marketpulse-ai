import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    // Global excludes. `.hotfix-backup-*` folders hold file backups made by
    // the installer/hotfix scripts; they must never reach the type-checked
    // rules — a backup copy of a src file sits outside every tsconfig
    // project, so projectService would CRASH the lint gate instead of just
    // reporting findings (seen live on a Windows box whose frontend/ still
    // held a leftover backup folder).
    ignores: ["dist", "node_modules", "**/.hotfix-backup-*/**", "**/.hotfix-backup-*"],
  },
  js.configs.recommended,
  ...tseslint.configs.strictTypeChecked,
  {
    // The e2e walkthrough + Playwright config are linted under the SAME
    // type-checked rules as src (v8.2 gate: no lint escape hatch for the
    // browser suite).
    files: [
      "src/**/*.{ts,tsx}",
      "e2e/**/*.ts",
      "vite.config.ts",
      "playwright.config.ts",
    ],
    languageOptions: {
      globals: { ...globals.browser },
      parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname },
    },
    plugins: { "react-hooks": reactHooks },
    rules: { ...reactHooks.configs.recommended.rules },
  },
  { files: ["eslint.config.js"], ...tseslint.configs.disableTypeChecked },
);
