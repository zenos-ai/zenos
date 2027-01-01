from zenos.build.ts_code import _parser


def _parse_and_get_body(source: str):
    tree = _parser("typescript").parse(source.encode())

    def find_function_body(node):
        if node.type in ("function_declaration", "method_definition"):
            return node.child_by_field_name("body")
        for child in node.children:
            found = find_function_body(child)
            if found is not None:
                return found
        return None

    return source.encode(), find_function_body(tree.root_node)


def _facts(source: str) -> dict:
    from zenos.build.ts_facts import facts_of

    src_bytes, body = _parse_and_get_body(source)
    return facts_of(src_bytes, body)


def test_facts_of_detects_fs_write():
    facts = _facts("function f() { fs.writeFileSync('a', 'b'); }")
    assert "fs.writeFileSync" in facts["effects"]


def test_facts_of_detects_fs_delete():
    facts = _facts("function f() { fs.unlinkSync('a'); }")
    assert "fs.unlinkSync" in facts["effects"]


def test_facts_of_detects_throw():
    facts = _facts("function f() { throw new Error('bad'); }")
    assert any("Error" in r for r in facts["raises"])


def test_facts_of_detects_zod_parse_as_a_check():
    facts = _facts("function f() { schema.parse(input); }")
    assert "schema.parse" in facts["checks"]


def test_facts_of_detects_joi_validate_as_a_check():
    facts = _facts("function f() { schema.validate(input); }")
    assert "schema.validate" in facts["checks"]


def test_facts_of_detects_generic_effect_verbs():
    facts = _facts("function f() { db.create(x); db.delete(y); }")
    assert "db.create" in facts["effects"]
    assert "db.delete" in facts["effects"]


def test_facts_of_empty_for_a_plain_function():
    facts = _facts("function f() { return 1 + 1; }")
    assert facts == {}


def test_facts_of_dedupes_repeated_calls():
    facts = _facts("function f() { fs.writeFileSync('a'); fs.writeFileSync('b'); }")
    assert facts["effects"].count("fs.writeFileSync") == 1
