"""Java and Go read with their structure, and every other text file still a node (zenos.build.any_code)."""
import json
import subprocess
import textwrap
from pathlib import Path

from zenos.build.any_code import import_code, plain_files
from zenos.build.tree_code import import_repo_tree
from zenos.store.schema import Store


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text))


def _java(root: Path) -> None:
    _write(root / "src/main/java/com/shop/Cart.java", """
        package com.shop;

        import com.shop.money.Prices;
        import java.util.List;

        /** A customer's basket of items. */
        public class Cart {
            /** Adds up the items, in cents. */
            public long total(List<Long> items) {
                long sum = this.subtotal(items);
                return Prices.withTax(sum);
            }
            private long subtotal(List<Long> items) { return items.stream().mapToLong(i -> i).sum(); }
        }
        """)
    _write(root / "src/main/java/com/shop/money/Prices.java", """
        package com.shop.money;

        public final class Prices {
            public static long withTax(long cents) { return cents * 121 / 100; }
        }
        """)
    _write(root / "src/test/java/com/shop/CartTest.java", """
        package com.shop;
        class CartTest { void totals() { new Cart().total(java.util.List.of(1L)); } }
        """)


def _go(root: Path) -> None:
    _write(root / "go.mod", "module example.com/shop\n\ngo 1.22\n")
    _write(root / "cart/cart.go", """
        package cart

        import (
            "fmt"
            "example.com/shop/money"
        )

        // Cart is a customer's basket of items.
        type Cart struct{ Items []int64 }

        // Total adds up the items, in cents.
        func (c *Cart) Total() int64 {
            fmt.Println("total")
            return money.WithTax(c.subtotal())
        }

        func (c *Cart) subtotal() int64 { return sum(c.Items) }

        func sum(xs []int64) int64 { var s int64; for _, x := range xs { s += x }; return s }
        """)
    _write(root / "money/money.go", """
        package money

        // WithTax adds the sales tax.
        func WithTax(cents int64) int64 { return cents * 121 / 100 }
        """)
    _write(root / "cart/cart_test.go", "package cart\n\nfunc TestTotal() {}\n")


def _graph(store):
    nodes = {r[0]: json.loads(r[1]) for r in store.con.execute("SELECT id, body FROM nodes").fetchall()}
    edges = {(s, d, t) for s, d, t in store.con.execute("SELECT src, dst, type FROM edges").fetchall()}
    return nodes, edges


def test_java_types_methods_imports_and_calls(tmp_path):
    _java(tmp_path / "repo")
    with Store.open(tmp_path / "g.duckdb", scope="private") as store:
        counts = import_repo_tree(tmp_path / "repo", store, "shop")
        nodes, edges = _graph(store)
    cart = "shop:src/main/java/com/shop/Cart.java"
    prices = "shop:src/main/java/com/shop/money/Prices.java"
    assert counts["module"] == 3 and counts["class"] == 3 and counts["method"] == 4
    assert nodes[f"{cart}::Cart"]["doc"] == "A customer's basket of items."
    assert nodes[f"{cart}::Cart.total"]["doc"] == "Adds up the items, in cents."
    assert (cart, prices, "imports") in edges and (cart, "java.util.List", "imports") in edges
    assert (f"{cart}::Cart.total", f"{cart}::Cart.subtotal", "calls") in edges  # this.subtotal()
    assert (f"{cart}::Cart.total", f"{prices}::Prices.withTax", "calls") in edges  # through the import


def test_go_types_methods_imports_and_calls(tmp_path):
    _go(tmp_path / "repo")
    with Store.open(tmp_path / "g.duckdb", scope="private") as store:
        import_repo_tree(tmp_path / "repo", store, "shop")
        nodes, edges = _graph(store)
    cart, money = "shop:cart/cart.go", "shop:money/money.go"
    assert nodes[f"{cart}::Cart"]["kind"] == "class" and nodes[f"{cart}::Cart.Total"]["kind"] == "method"
    assert nodes[f"{cart}::sum"]["kind"] == "function"
    assert nodes[f"{cart}::Cart.Total"]["doc"] == "Total adds up the items, in cents."
    assert (cart, money, "imports") in edges and (cart, "fmt", "imports") in edges
    assert (f"{cart}::Cart.Total", f"{cart}::Cart.subtotal", "calls") in edges  # c.subtotal(), c the receiver
    assert (f"{cart}::Cart.subtotal", f"{cart}::sum", "calls") in edges
    assert (f"{cart}::Cart.Total", f"{money}::WithTax", "calls") in edges


def test_go_and_java_tests_are_known_by_their_languages_own_rules():
    from zenos.work.git_changes import is_test_path
    assert is_test_path("cart/cart_test.go") and not is_test_path("cart/cart.go")
    assert is_test_path("src/test/java/com/shop/CartTest.java")
    assert not is_test_path("src/main/java/com/shop/Cart.java")


def test_one_import_reads_every_language_and_keeps_other_files_as_nodes(tmp_path):
    repo = tmp_path / "repo"
    _java(repo)
    _go(repo)
    _write(repo / "app.py", "def run():\n    return 1\n")
    _write(repo / "web/main.ts", "export function start(): number { return 1 }\n")
    _write(repo / "lib/report.rb", "class Report\n  def total; end\nend\n")
    _write(repo / "README.md", "# Shop\n")
    (repo / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0")
    _write(repo / "build/out.txt", "generated\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _write(repo / ".gitignore", "secret.env\n")
    _write(repo / "secret.env", "TOKEN=x\n")
    assert "lib/report.rb" in plain_files(repo) and "go.mod" in plain_files(repo)
    assert not {"README.md", "logo.png", "secret.env", "build/out.txt"} & set(plain_files(repo))
    with Store.open(tmp_path / "g.duckdb", scope="private") as store:
        counts = import_code(repo, store, "shop")
        nodes, edges = _graph(store)
    assert counts["languages"] == ["python", "ts/js", "java/go"]
    assert counts["plain"] == len(plain_files(repo))
    assert nodes["shop:lib/report.rb"] == {"kind": "module", "repo": "shop", "file": "lib/report.rb", "language": "rb"}
    assert ("repo:shop", "shop:lib/report.rb", "contains") in edges
    assert ("repo:shop", "shop:cart/cart.go", "contains") in edges and ("repo:shop", "shop:web/main.ts", "contains") in edges
    assert sum(1 for n in nodes if n == "repo:shop") == 1
    assert store_count(tmp_path / "g.duckdb") == 1


def store_count(path):
    with Store.open(path, scope="private") as store:
        return store.con.execute("SELECT count(*) FROM nodes WHERE id = 'repo:shop'").fetchone()[0]
