# greenbluff Rule Reference

Every rule in `greenbluff` is 100% deterministic, offline, and backed by either a polyglot Tree-sitter AST node (Tier 1) or a live shadow-worktree test execution proof (Tier 2).

## Tier-1 Polyglot AST Rules

### `SELF_MOCK` (`HIGH`)
- **What it detects:** A test mocks, patches, or spies on a function, method, or class that was modified in the same diff (`unittest.mock.patch`, `monkeypatch.setattr`, `mocker.patch`, `vi.spyOn`, `vi.mock`, `jest.spyOn`, `jest.mock`, `sinon.stub`).
- **Why it matters:** Mocking the exact unit you just changed proves nothing about the new implementation.
- **Safe pattern:** Call the modified unit directly and mock only external I/O boundaries (HTTP, clocks, third-party SDKs).

### `WEAKENED_ASSERT` (`HIGH`)
- **What it detects:** Removing strict value/exception assertions (`==`, `assertEqual`, `toEqual`, `pytest.raises`, `assert_eq!`) and replacing them with weak existence/truthiness checks (`is not None`, `toBeDefined`, `toBeTruthy`, `assert True`), dropping assertions in a modified test hunk, or deleting/emptying an entire test file containing assertions.

### `HOLLOW_TEST` (`HIGH`)
- **What it detects:** New or modified test functions (`test_*`, `it(...)`, `test(...)`, `Test*`, `#[test]`) whose AST body contains zero real assertions. Tautologies (`assert True`, `assert 1`) and commented-out assertions (`pass # assert x == 1`) are explicitly rejected.

### `SILENCED_GATE` (`HIGH`)
- **What it detects:** Unconditional skip/xfail/ignore decorators or calls (`@pytest.mark.skip`, `@pytest.mark.skipif(True, ...)`, `@pytest.mark.xfail`, `it.skip`, `test.skip`, `t.Skip`, `#[ignore]`) and commented-out assertions in test files.
- **Note:** Conditional platform/dependency guards like `@pytest.mark.skipif(shutil.which("docker") is None, ...)` are intentionally allowed to prevent false positives.

### `SWALLOWED_ERROR` (`MEDIUM`)
- **What it detects:** Broad silent exception handlers added in the diff (`except: pass`, `except Exception: pass`, `except BaseException: pass`, empty JS/TS `catch {}`). Narrow expected cleanup handlers (e.g., `except ProcessLookupError: pass`) are intentionally allowed.

### `FIXTURE_OVERFIT` (`HIGH`)
- **What it detects:** Production conditional branches added in the diff that hardcode distinctive sentinel string literals appearing in test files from the same diff (e.g., `if coupon == "TEST_COUPON_999": return 50`).

### `UNASSERTED_GUARD` (`MEDIUM`)
- **What it detects:** Newly added conditional `raise` / `throw` error guards in production files when no test file referencing that module adds a corresponding negative/exception assertion (`pytest.raises`, `assertRaises`, `toThrow`, `rejects`, `err != nil`, `should_panic`).

## Tier-2 Live Diff Mutation Rule

### `SURVIVING_MUTANT` (`HIGH`)
- **Operators:** `DROP_GUARD`, `REMOVE_RAISE`, `INVERT_GUARD`, `FLIP_RETURN_BOOL`, `BOUNDARY_SHIFT` (`>` ↔ `>=`, `<` ↔ `<=`).
- **Noise prevention:** Logging statements (`logger.*`, `logging.*`, `print`, `console.*`, `fmt.Print*`, `println!`), docstrings, comments, and type annotations are excluded. Every mutant is syntax-checked via Tree-sitter before execution.
- **Proof:** Emits a 2-line unified diff proving the exact production line mutation under which impacted tests still exited `0`.
