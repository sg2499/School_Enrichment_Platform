// Phase 5 Batch 2 (A-046, 14 Dec 2026): identical reads made at the same
// moment go out once; nothing is kept after the answer, nothing is shared
// across a change, and each caller gets its own copy.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { createSharedGet, paramsKey } from "../../.test-build/lib/sharedRequests.mjs";

/** A fake api.get whose answers are released by hand. */
function fakeApi({ role = "ADMIN" } = {}) {
  const calls = [];
  let generation = 0;
  const state = { role };
  const get = (path, config) => {
    let resolve, reject;
    const promise = new Promise((res, rej) => {
      resolve = res;
      reject = rej;
    });
    calls.push({ path, config, resolve, reject });
    return promise;
  };
  const shared = createSharedGet({ get, role: () => state.role, generation: () => generation });
  return {
    calls,
    state,
    ...shared,
    change: () => {
      generation += 1;
    },
  };
}

const flush = () => new Promise((r) => setTimeout(r, 0));

describe("sharedGet", () => {
  test("two identical reads at the same moment send one request, and each caller gets its own copy", async () => {
    const f = fakeApi();
    const a = f.sharedGet("/curriculum-admin/boards");
    const b = f.sharedGet("/curriculum-admin/boards");
    assert.equal(f.calls.length, 1);
    f.calls[0].resolve({ status: 200, data: { boards: [{ id: "b1" }] } });
    const [ra, rb] = await Promise.all([a, b]);
    assert.deepEqual(ra.data, { boards: [{ id: "b1" }] });
    assert.deepEqual(rb.data, ra.data);
    ra.data.boards.push({ id: "changed" });
    assert.equal(rb.data.boards.length, 1, "one caller's copy can't change another's");
    assert.equal(ra.status, 200);
  });

  test("nothing is kept: a read after the answer arrives asks again", async () => {
    const f = fakeApi();
    const a = f.sharedGet("/curriculum-admin/chapters");
    f.calls[0].resolve({ data: { chapters: [] } });
    await a;
    await flush();
    f.sharedGet("/curriculum-admin/chapters");
    assert.equal(f.calls.length, 2);
    assert.equal(f.inFlightCount(), 1);
  });

  test("a failed read is shared with whoever asked at the same moment, then forgotten, so Try Again asks again", async () => {
    const f = fakeApi();
    const a = f.sharedGet("/curriculum-admin/chapters");
    const b = f.sharedGet("/curriculum-admin/chapters");
    const boom = Object.assign(new Error("Network Error"), { code: "ERR_NETWORK" });
    f.calls[0].reject(boom);
    await assert.rejects(a, (e) => e === boom);
    await assert.rejects(b, (e) => e === boom);
    await flush();
    assert.equal(f.inFlightCount(), 0);
    f.sharedGet("/curriculum-admin/chapters");
    assert.equal(f.calls.length, 2);
  });

  test("a read made after a change is never answered by one that began before it", () => {
    const f = fakeApi();
    f.sharedGet("/curriculum-admin/school-curriculum-maps");
    f.change(); // a save started (or finished) in between
    f.sharedGet("/curriculum-admin/school-curriculum-maps");
    assert.equal(f.calls.length, 2);
  });

  test("different parameters, roles or kinds of answer are different reads", () => {
    const f = fakeApi();
    f.sharedGet("/curriculum-admin/chapters", { params: { board_id: "b1" } });
    f.sharedGet("/curriculum-admin/chapters", { params: { board_id: "b2" } });
    f.sharedGet("/curriculum-admin/chapters", { params: { board_id: "b1" }, headers: { "X-Auth-Role": "SUPER_ADMIN" } });
    f.state.role = "TEACHER";
    f.sharedGet("/curriculum-admin/chapters", { params: { board_id: "b1" } });
    f.sharedGet("/auth/profile-photo/u1", { responseType: "blob" });
    f.sharedGet("/auth/profile-photo/u1");
    assert.equal(f.calls.length, 6);
  });

  test("the page's read and a tab's read of the same list are recognised as the same", () => {
    // Super Admin: the page asks with no filters; the Chapters tab sends its
    // three filters, all empty (undefined), which axios leaves out.
    const f = fakeApi({ role: "SUPER_ADMIN" });
    f.sharedGet("/curriculum-admin/chapters", { params: {} });
    f.sharedGet("/curriculum-admin/chapters", { params: { board_id: undefined, class_level_id: undefined, discipline_id: undefined } });
    // A school admin: the page asks with params {}; the calendar with none at all.
    const g = fakeApi();
    g.sharedGet("/curriculum-admin/school-curriculum-maps", { params: {} });
    g.sharedGet("/curriculum-admin/school-curriculum-maps", undefined);
    // The role header written out is the same role as the page's own.
    g.sharedGet("/curriculum-admin/boards");
    g.sharedGet("/curriculum-admin/boards", { headers: { "x-auth-role": "ADMIN" } });
    assert.equal(f.calls.length, 1);
    assert.equal(g.calls.length, 2);
  });

  test("a picture is shared as it is", async () => {
    const f = fakeApi();
    const a = f.sharedGet("/auth/profile-photo/u1", { responseType: "blob" });
    const b = f.sharedGet("/auth/profile-photo/u1", { responseType: "blob" });
    const blob = new Blob(["png"], { type: "image/png" });
    f.calls[0].resolve({ data: blob });
    const [ra, rb] = await Promise.all([a, b]);
    assert.equal(ra.data, blob);
    assert.equal(rb.data, blob);
  });

  test("paramsKey leaves out what axios leaves out, and nothing else", () => {
    assert.equal(paramsKey(undefined), "");
    assert.equal(paramsKey({}), "");
    assert.equal(paramsKey({ a: undefined, b: null }), "");
    assert.equal(paramsKey({ b: "2", a: 1 }), paramsKey({ a: "1", b: 2 }));
    assert.notEqual(paramsKey({ a: "" }), "");
  });
});
