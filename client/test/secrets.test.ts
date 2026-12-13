import { describe, expect, it } from "vitest";

import { blockReason, findSecrets, validBsn, validIban } from "../src/hook/secrets.js";

const kinds = (text: string) => findSecrets(text).map((f) => f.kind);

describe("findSecrets", () => {
  it.each([
    ["key AKIAIOSFODNN7EXAMPLE", "an AWS access key"],
    ["aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "an AWS secret key"],
    ["token ghp_0123456789abcdefghijABCDEFGHIJ012345", "a GitHub token"], // gitleaks:allow (made up, for the redaction test)
    ["-----BEGIN OPENSSH PRIVATE KEY-----\nb3Bl", "a private key"],
    ["-----BEGIN RSA PRIVATE KEY-----", "a private key"],
    ["DB_PASSWORD=hunter2hunter2", "a password or secret"],
    ['config: { "password": "S3cr3t!pass" }', "a password or secret"],
    ["pay to NL91ABNA0417164300 today", "an IBAN"],
    ["IBAN NL91 ABNA 0417 1643 00", "an IBAN"],
    ["zijn BSN is 111222333", "a BSN"],
  ])("finds %s", (text, kind) => {
    expect(kinds(text)).toContain(kind);
  });

  it.each([
    "Run this exact Bash command and reply with only its output: echo hi",
    "password=<your password>",
    "set password: ${DB_PASSWORD}",
    "the password field must be at least 8 characters",
    "NL91ABNA0417164301 has a bad checksum",
    "order 111222333 shipped",
    "BSN 123456789 fails the elfproef",
    "AKIA is the prefix of AWS keys",
    "commit 3f2c1a9b4e5d6f7a8b9c0d1e2f3a4b5c6d7e8f9a",
  ])("does not flag %s", (text) => {
    expect(kinds(text)).toEqual([]);
  });

  it("checks IBAN and BSN checksums", () => {
    expect(validIban("GB82WEST12345698765432")).toBe(true);
    expect(validIban("GB82WEST12345698765433")).toBe(false);
    expect(validBsn("111222333")).toBe(true);
    expect(validBsn("123456789")).toBe(false);
  });

  it("names what it found, never the value", () => {
    const reason = blockReason(findSecrets("AKIAIOSFODNN7EXAMPLE and NL91ABNA0417164300"));
    expect(reason).toContain("an AWS access key and an IBAN");
    expect(reason).not.toContain("AKIAIOSFODNN7EXAMPLE");
  });
});
