/**
 * lib/signInRole.ts -- which of the three ways in is chosen on the sign-in
 * page. Each takes only its own kind of account (the server refuses right
 * details on the wrong one), so where the card stands matters: these tests
 * hold the rules that move it. Only a person moves it, by pressing one of
 * the three (or the "Switch To" button the server's refusal offers). Before
 * anything is pressed the page may open on the way in a session ended on,
 * or the one used here last. Nothing typed into the boxes ever moves it
 * (NEW-SIGNIN-1, 9 Dec 2026), and it remembers a role, never a person.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import * as signInRoleModule from "../../.test-build/lib/signInRole.mjs";
import { SIGN_IN_COPY } from "../../.test-build/lib/signInCopy.mjs";

const {
  DEFAULT_SIGN_IN_ROLE,
  SIGN_IN_ROLES,
  rememberSignInRole,
  rememberedSignInRole,
  signInRoleForAccount,
  wayInForPath,
  wayInFromServer,
} = signInRoleModule;

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const LOGIN_PAGE = readFileSync(resolve(ROOT, "app/login/page.tsx"), "utf8");

/** The body of `function name(...) { ... }` in the sign-in page, by brace counting. */
function functionBody(name) {
  const start = LOGIN_PAGE.search(new RegExp(`function ${name}\\(`));
  assert.ok(start >= 0, `the sign-in page has no function ${name}`);
  const open = LOGIN_PAGE.indexOf("{", LOGIN_PAGE.indexOf(")", start));
  let depth = 0;
  for (let i = open; i < LOGIN_PAGE.length; i++) {
    if (LOGIN_PAGE[i] === "{") depth++;
    if (LOGIN_PAGE[i] === "}" && --depth === 0) return LOGIN_PAGE.slice(open, i + 1);
  }
  throw new Error(`function ${name} never closes`);
}

function fakeStorage(initial = {}) {
  const items = new Map(Object.entries(initial));
  return {
    getItem: (key) => (items.has(key) ? items.get(key) : null),
    setItem: (key, value) => void items.set(key, String(value)),
    _items: items,
  };
}

describe("signInRoleForAccount", () => {
  test("admin and super admin share one way in", () => {
    assert.equal(signInRoleForAccount("ADMIN"), "ADMIN");
    assert.equal(signInRoleForAccount("SUPER_ADMIN"), "ADMIN");
    assert.equal(signInRoleForAccount("TEACHER"), "TEACHER");
    assert.equal(signInRoleForAccount("STUDENT"), "STUDENT");
  });

  test("an unknown role is no role", () => {
    for (const value of ["", "PARENT", "student", null, undefined]) assert.equal(signInRoleForAccount(value), null);
  });
});

describe("remembering the way in", () => {
  test("round trip, by role", () => {
    const store = fakeStorage();
    assert.equal(rememberedSignInRole(store), null);
    rememberSignInRole("TEACHER", store);
    assert.equal(rememberedSignInRole(store), "TEACHER");
    rememberSignInRole("SUPER_ADMIN", store);
    assert.equal(rememberedSignInRole(store), "ADMIN");
  });

  test("only the role is ever written -- one key, one of three words", () => {
    const store = fakeStorage();
    rememberSignInRole("STUDENT", store);
    assert.deepEqual([...store._items.entries()], [["school_enrichment_last_sign_in_role", "STUDENT"]]);
  });

  test("an unknown role is not remembered, and does not erase what was", () => {
    const store = fakeStorage();
    rememberSignInRole("TEACHER", store);
    rememberSignInRole("PARENT", store);
    rememberSignInRole(null, store);
    assert.equal(rememberedSignInRole(store), "TEACHER");
  });

  test("a tampered or stale value reads as nothing", () => {
    assert.equal(rememberedSignInRole(fakeStorage({ school_enrichment_last_sign_in_role: "ROOT" })), null);
    assert.equal(rememberedSignInRole(fakeStorage({ school_enrichment_last_sign_in_role: "" })), null);
  });

  test("storage that is missing or throws is the same as nothing remembered", () => {
    const broken = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    };
    assert.doesNotThrow(() => rememberSignInRole("TEACHER", broken));
    assert.equal(rememberedSignInRole(broken), null);
    assert.doesNotThrow(() => rememberSignInRole("TEACHER", null));
    assert.equal(rememberedSignInRole(null), null);
  });
});

describe("the three ways in", () => {
  test("student first: the default, and the first tab", () => {
    assert.deepEqual(SIGN_IN_ROLES, ["STUDENT", "TEACHER", "ADMIN"]);
    assert.equal(DEFAULT_SIGN_IN_ROLE, "STUDENT");
  });
});

describe("wayInFromServer", () => {
  test("the three ways in, exactly as the server names them", () => {
    for (const role of SIGN_IN_ROLES) assert.equal(wayInFromServer(role), role);
  });

  test("anything else is nothing: it came from outside this program", () => {
    for (const value of ["SUPER_ADMIN", "student", "", " TEACHER", null, undefined, 1, {}, ["ADMIN"]]) {
      assert.equal(wayInFromServer(value), null, JSON.stringify(value));
    }
  });
});

describe("wayInForPath: the page a session ended on says which way in", () => {
  test("each workspace's addresses", () => {
    assert.equal(wayInForPath("/student/practice"), "STUDENT");
    assert.equal(wayInForPath("/teacher/tracker?tab=review"), "TEACHER");
    assert.equal(wayInForPath("/admin/people"), "ADMIN");
  });

  test("anything else says nothing, and the last way in used here is the fallback", () => {
    for (const path of ["/login", "/", "", "/students/x", "/teacher", "teacher/dashboard", "//evil.example/teacher/", null, undefined, 7]) {
      assert.equal(wayInForPath(path), null, String(path));
    }
  });
});

describe("the way in stays where the person put it (NEW-SIGNIN-1)", () => {
  // Shailesh, 9 Dec 2026: "once a user selects a role tab it should never
  // remove the user from their selected tab". The card used to move to
  // Student or Teacher when the first box began STU- or TCH-. Chrome hands a
  // saved sign-in to the page only at the first click or key anywhere, so
  // the move came at no fixed moment, and pressing a tab could empty the
  // boxes and set Chrome filling them again. And each school chooses its
  // own codes: a shape says nothing about who someone is.

  test("nothing that reads a way in off what is typed is left to use", () => {
    for (const name of ["followIdentifier", "identifierIsForAnotherWayIn", "signInRoleFromIdentifier"]) {
      assert.equal(signInRoleModule[name], undefined, `lib/signInRole.ts still exports ${name}`);
    }
  });

  test("the sign-in page reads nothing off the identifier's shape", () => {
    for (const name of ["followIdentifier", "identifierIsForAnotherWayIn", "signInRoleFromIdentifier", "WayInState"]) {
      assert.ok(!LOGIN_PAGE.includes(name), `app/login/page.tsx still uses ${name}`);
    }
    assert.doesNotMatch(LOGIN_PAGE, /["'`](stu|tch)-/i, "the page still looks for a STU- or TCH- start");
  });

  test("typing in either box never changes the way in", () => {
    assert.doesNotMatch(functionBody("handleIdentifierChange"), /setSignInRole/, "the first box moves the way in");
    const passwordBox = LOGIN_PAGE.slice(LOGIN_PAGE.indexOf("value={password}"));
    const handler = passwordBox.slice(passwordBox.indexOf("onChange="), passwordBox.indexOf("aria-invalid="));
    assert.match(handler, /setPassword\(event\.target\.value\)/, "the password box's handler was not found");
    assert.doesNotMatch(handler, /setSignInRole/, "the password box moves the way in");
  });

  test("the way in is set in four places only, and none reads what was typed", () => {
    // A press (chooseSignInRole, which the server's Switch button also
    // uses); the way in to open on, before anything is pressed; and two
    // steps after the server has accepted the details: a new password to
    // choose, which is that account's own way in, and the two-factor step,
    // which only admins have. A fifth is a new way for the card to move by
    // itself: think twice.
    const calls = LOGIN_PAGE.split("\n").filter((line) => line.includes("setSignInRole(")).map((line) => line.trim());
    assert.deepEqual(calls, [
      "if (startOn && !chosenByHand.current) setSignInRole(startOn);",
      "setSignInRole(role);",
      "setSignInRole(user.role);",
      'setSignInRole("ADMIN");',
    ]);
    assert.match(functionBody("afterSignIn"), /setSignInRole\(user\.role\)/);
  });

  test("pressing a way in keeps both boxes as they are", () => {
    const body = functionBody("chooseSignInRole");
    assert.match(body, /setSignInRole\(role\)/);
    assert.doesNotMatch(body, /setIdentifier|setPassword/, "pressing a way in empties a box");
  });

  test("the way in to open on is applied only while nothing has been pressed", () => {
    // The mount effect reads the session that ended, or the way in last used
    // here. If someone has already pressed one (a fast click before the
    // effect runs), theirs wins.
    assert.match(LOGIN_PAGE, /chosenByHand/);
    assert.match(functionBody("chooseSignInRole"), /chosenByHand\.current = true/);
    assert.match(LOGIN_PAGE, /if \(startOn && !chosenByHand\.current\) setSignInRole\(startOn\)/);
  });

  test("the boxes' hints show no code shape, for any way in", () => {
    for (const role of SIGN_IN_ROLES) {
      const { placeholder } = SIGN_IN_COPY[role];
      assert.doesNotMatch(placeholder, /STU-|TCH-/i, `${role}: "${placeholder}"`);
      assert.doesNotMatch(placeholder, /[A-Z]{2,}-[A-Z0-9]{2,}/, `${role}: "${placeholder}" shows a code shape`);
    }
    assert.equal(SIGN_IN_COPY.STUDENT.placeholder, "Your student code or email");
    assert.equal(SIGN_IN_COPY.TEACHER.placeholder, "Your teacher code or email");
    assert.equal(SIGN_IN_COPY.ADMIN.placeholder, "you@school.in");
  });
});
