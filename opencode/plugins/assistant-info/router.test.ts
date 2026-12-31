// Run: node --test router.test.ts   (Node 22.18 or newer strips the types itself)
import assert from "node:assert/strict"
import { test } from "node:test"
import { routerOrigin } from "./router.ts"

test("the option wins over the environment", () => {
  assert.equal(routerOrigin("https://a.example.org/", { N2SN_ROUTER_URL: "https://b.example.org" }), "https://a.example.org")
})

test("the environment is used when there is no option", () => {
  assert.equal(routerOrigin(undefined, { N2SN_ROUTER_URL: "https://b.example.org" }), "https://b.example.org")
  assert.equal(routerOrigin("", { N2SN_ROUTER_URL: "https://b.example.org" }), "https://b.example.org")
})

test("nothing is found without either", () => {
  assert.equal(routerOrigin(undefined, {}), "")
})

test("only an http or https address is accepted, as its origin", () => {
  assert.equal(routerOrigin(undefined, { N2SN_ROUTER_URL: "https://b.example.org/x?y#z" }), "https://b.example.org")
  assert.equal(routerOrigin(undefined, { N2SN_ROUTER_URL: "javascript:alert(1)" }), "")
  assert.equal(routerOrigin(undefined, { N2SN_ROUTER_URL: "not a url" }), "")
})
