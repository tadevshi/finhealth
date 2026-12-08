"""Browser-independent regressions for the shared theme component's storage fallbacks."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

BASE_TEMPLATE = Path(__file__).resolve().parents[1] / "app" / "web" / "templates" / "base.html"

NODE_HARNESS = r"""
const assert = require('node:assert/strict');

let alpineInit = null;
let registeredFactory = null;

function resetRuntime({ failStorage = true, persistedTheme = null, systemMatches = false } = {}) {
  const classes = new Set();
  const storageCalls = [];
  let changeHandler = null;
  const systemPrefersDark = {
    matches: systemMatches,
    addEventListener(event, handler) {
      if (event === 'change') { changeHandler = handler; }
    },
  };

  globalThis.document = {
    documentElement: {
      classList: {
        add(name) { classes.add(name); },
        remove(name) { classes.delete(name); },
        toggle(name, force) {
          const enabled = force === undefined ? !classes.has(name) : Boolean(force);
          if (enabled) { classes.add(name); } else { classes.delete(name); }
          return enabled;
        },
        contains(name) { return classes.has(name); },
      },
    },
    addEventListener(event, handler) {
      if (event === 'alpine:init') { alpineInit = handler; }
    },
  };
  globalThis.window = {
    matchMedia() { return systemPrefersDark; },
    Alpine: {
      data(name, factory) {
        assert.equal(name, 'darkMode');
        registeredFactory = factory;
      },
    },
  };
  globalThis.localStorage = {
    getItem(key) {
      storageCalls.push(['getItem', key]);
      if (failStorage) { throw new Error('read denied'); }
      return persistedTheme;
    },
    setItem(key, value) {
      storageCalls.push(['setItem', key, String(value)]);
      if (failStorage) { throw new Error('write denied'); }
      persistedTheme = String(value);
    },
    removeItem(key) {
      storageCalls.push(['removeItem', key]);
      if (failStorage) { throw new Error('remove denied'); }
      persistedTheme = null;
    },
  };

  return { classes, storageCalls, systemPrefersDark, emitChange() {
    assert.equal(typeof changeHandler, 'function');
    changeHandler();
  } };
}

function mount(options = {}) {
  const runtime = resetRuntime(options);
  if (alpineInit === null) { require(process.argv[2]); }
  alpineInit();
  assert.equal(typeof registeredFactory, 'function');
  const component = registeredFactory();
  component.init();
  return { ...runtime, component };
}

function verifySessionOverrideWithFailingStorage() {
  const calls = [];
  const darkRuntime = mount({ failStorage: true, persistedTheme: null, systemMatches: false });
  calls.push(...darkRuntime.storageCalls);
  darkRuntime.component.toggle(); // explicit in-memory dark
  assert.equal(darkRuntime.component.isDark, true);
  assert.equal(darkRuntime.classes.has('dark'), true);
  darkRuntime.systemPrefersDark.matches = true;
  darkRuntime.emitChange();
  assert.equal(darkRuntime.component.isDark, true, 'OS change must not overwrite session dark');
  assert.equal(darkRuntime.classes.has('dark'), true);
  darkRuntime.systemPrefersDark.matches = false;
  darkRuntime.emitChange();
  assert.equal(darkRuntime.component.isDark, true, 'OS change must not overwrite session dark');
  calls.push(...darkRuntime.storageCalls);

  const lightRuntime = mount({ failStorage: true, persistedTheme: null, systemMatches: true });
  lightRuntime.classes.add('dark');
  lightRuntime.component.isDark = true;
  lightRuntime.component.toggle(); // explicit in-memory light
  assert.equal(lightRuntime.component.isDark, false);
  assert.equal(lightRuntime.classes.has('dark'), false);
  assert.equal(lightRuntime.classes.has('light'), true);
  lightRuntime.systemPrefersDark.matches = false;
  lightRuntime.emitChange();
  assert.equal(lightRuntime.component.isDark, false, 'OS change must not overwrite session light');
  assert.equal(lightRuntime.classes.has('dark'), false);
  assert.equal(lightRuntime.classes.has('light'), true);
  lightRuntime.systemPrefersDark.matches = true;
  lightRuntime.emitChange();
  assert.equal(lightRuntime.component.isDark, false, 'OS change must not overwrite session light');
  calls.push(...lightRuntime.storageCalls);

  const returnRuntime = mount({ failStorage: true, persistedTheme: null, systemMatches: false });
  returnRuntime.component.toggle(); // explicit dark
  returnRuntime.component.toggle(); // return to system; removeItem throws
  assert.equal(returnRuntime.component.isDark, false);
  returnRuntime.systemPrefersDark.matches = true;
  returnRuntime.emitChange();
  assert.equal(returnRuntime.component.isDark, true, 'return to system follows OS dark');
  returnRuntime.systemPrefersDark.matches = false;
  returnRuntime.emitChange();
  assert.equal(returnRuntime.component.isDark, false, 'return to system follows OS light');
  calls.push(...returnRuntime.storageCalls);

  const readRuntime = mount({ failStorage: true, persistedTheme: null, systemMatches: false });
  readRuntime.systemPrefersDark.matches = true;
  readRuntime.emitChange(); // no session/persisted choice: readStoredTheme attempts storage
  calls.push(...readRuntime.storageCalls);

  assert(calls.some(([method]) => method === 'getItem'), 'storage reads attempted');
  assert(calls.some(([method]) => method === 'setItem'), 'storage writes attempted');
  assert(calls.some(([method]) => method === 'removeItem'), 'storage removal attempted');
}

function verifyPersistedOverridesStillWin() {
  const darkRuntime = mount({ failStorage: false, persistedTheme: 'dark', systemMatches: true });
  darkRuntime.classes.add('dark');
  darkRuntime.component.isDark = true;
  darkRuntime.systemPrefersDark.matches = false;
  darkRuntime.emitChange();
  assert.equal(darkRuntime.component.isDark, true);
  assert.equal(darkRuntime.classes.has('dark'), true);

  const lightRuntime = mount({ failStorage: false, persistedTheme: 'light', systemMatches: false });
  lightRuntime.classes.add('light');
  lightRuntime.component.isDark = false;
  lightRuntime.systemPrefersDark.matches = true;
  lightRuntime.emitChange();
  assert.equal(lightRuntime.component.isDark, false);
  assert.equal(lightRuntime.classes.has('dark'), false);
  assert.equal(lightRuntime.classes.has('light'), true);
}

function verifyPersistedReturnToSystem() {
  const runtime = mount({ failStorage: false, persistedTheme: 'dark', systemMatches: false });
  runtime.classes.add('dark');
  runtime.component.isDark = true;
  runtime.component.toggle(); // clear the persisted explicit choice and return to system
  assert.equal(runtime.component.isDark, false);
  runtime.systemPrefersDark.matches = true;
  runtime.emitChange();
  assert.equal(runtime.component.isDark, true);
  runtime.systemPrefersDark.matches = false;
  runtime.emitChange();
  assert.equal(runtime.component.isDark, false);
}

verifySessionOverrideWithFailingStorage();
verifyPersistedOverridesStillWin();
verifyPersistedReturnToSystem();
console.log('theme storage regressions passed');
"""


def test_theme_session_override_survives_os_changes_when_all_storage_throws(tmp_path: Path) -> None:
    node = shutil.which("node")
    assert node is not None, "Node.js is required for the dependency-free theme regression"

    source = BASE_TEMPLATE.read_text(encoding="utf-8")
    component_start = source.index("document.addEventListener('alpine:init'")
    component_end = source.index("</script>", component_start)
    component_path = tmp_path / "dark-mode.js"
    component_path.write_text(source[component_start:component_end], encoding="utf-8")

    harness_path = tmp_path / "theme-harness.js"
    harness_path.write_text(NODE_HARNESS, encoding="utf-8")
    result = subprocess.run(
        [node, str(harness_path), str(component_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr + result.stdout
