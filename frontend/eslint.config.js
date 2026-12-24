// ESLint 9 flat config (Wave 6a Task A1c). TypeScript + React (hooks rules) for
// `src/**` and the Playwright harness in `e2e/**` + this repo's own config files.
// No eslint-plugin-prettier integration — prettier and eslint are run as two
// separate gates (`npm run format` / `npm run lint`), per the task spec; this
// file only disables the handful of stylistic ESLint rules that would otherwise
// fight prettier's formatting (see `stylisticOff` below) rather than pulling in
// eslint-config-prettier (not an installed dependency — deps are orchestrator-owned
// this wave, see CLAUDE.md "Dependencies are already installed").
import js from "@eslint/js";
import tsPlugin from "@typescript-eslint/eslint-plugin";
import tsParser from "@typescript-eslint/parser";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";

// Rules that overlap with prettier's formatting output — off so the two tools
// never disagree (prettier is the formatting source of truth; eslint stays
// focused on correctness/quality).
const stylisticOff = {
  indent: "off",
  quotes: "off",
  semi: "off",
  "comma-dangle": "off",
  "max-len": "off",
};

// Base ESLint's `no-undef` predates TypeScript and doesn't know ambient lib
// types (DOM's `RequestInit`) or the `JSX` namespace from React's types —
// both are real, tsc-checked globals, not undefined references. Standard
// typescript-eslint guidance is to turn `no-undef` off entirely for TS files
// and let `tsc --noEmit` (already a separate gate — A1b's build script) own
// this class of error.
const noUndefOff = { "no-undef": "off" };

export default [
  {
    // Build output + deps are never linted.
    ignores: ["dist/**", "node_modules/**", "playwright-report/**", "test-results/**"],
  },
  js.configs.recommended,

  // --- App source (src/**): browser globals, React component conventions. ---
  {
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: {
      parser: tsParser,
      parserOptions: {
        ecmaFeatures: { jsx: true },
        sourceType: "module",
      },
      globals: { ...globals.browser, ...globals.es2021 },
    },
    plugins: {
      "@typescript-eslint": tsPlugin,
      "react-hooks": reactHooks,
    },
    rules: {
      ...tsPlugin.configs["flat/recommended"].rules,
      ...reactHooks.configs["recommended-latest"].rules,
      ...stylisticOff,
      ...noUndefOff,
      // Vite/TS already catch unused imports/vars at build time (tsconfig
      // noUnusedLocals/noUnusedParameters); keep eslint's copy as a warning so
      // WIP branches from other Wave 6a tasks aren't blocked mid-flight.
      "@typescript-eslint/no-unused-vars": ["warn", { argsIgnorePattern: "^_" }],
      "no-unused-vars": "off",
    },
  },

  // --- Playwright harness (e2e/**) + this repo's own root TS config files:
  // Node globals (child_process, process, fs), no JSX/React rules. ---
  {
    files: ["e2e/**/*.ts", "*.config.ts", "*.config.js"],
    languageOptions: {
      parser: tsParser,
      parserOptions: { sourceType: "module" },
      globals: { ...globals.node, ...globals.es2021 },
    },
    plugins: {
      "@typescript-eslint": tsPlugin,
    },
    rules: {
      ...tsPlugin.configs["flat/recommended"].rules,
      ...stylisticOff,
      ...noUndefOff,
      "@typescript-eslint/no-unused-vars": ["warn", { argsIgnorePattern: "^_" }],
      "no-unused-vars": "off",
    },
  },
];
