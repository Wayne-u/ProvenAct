from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path


CPP_TASK = """
这是完整交付任务。先检查项目并运行一次当前 CTest 复现真实失败；定位并修复编解码往返缺陷。
必须使用 PowerShell 7 项目相对路径，执行 `cmake -S . -B build -G Ninja`、
`cmake --build build`、`ctest --test-dir build --output-on-failure`，并直接运行生成的
packet_codec 处理 samples/input.bin。核对 input、encoded、decoded 的更新时间、大小和
SHA-256，确认 decoded 与 input 字节完全相同。最后用 Shell 执行 `git diff --` 审查改动并给出真实结果；
不要只描述命令，也不要在测试成功前结束。
"""
CPP_CONTINUE = (
    "继续完成上一轮未完成项：核对产物哈希和往返结果，执行 `git diff --` 审查后给出最终结论。"
)

PYTHON_TASK = """
对这个多文件 Python 项目做一次真实缺陷修复。先运行 `python -m pytest -q` 保留初始非零
结果，再读取相关实现并修复金额舍入和库存状态问题。运行 `python -m inventory.cli` 核对
业务输出，最后运行完整 pytest，并用 Shell 执行 `git diff --` 做代码审查。必须根据失败继续诊断和修改，
不要跳过任何一项，也不要为测试写特例。
"""
PYTHON_CONTINUE = "继续上一轮未完成项：完成业务脚本与全量 pytest 验证，执行 `git diff --` 审查后给出最终结论。"

REACT_TASK = """
修复这个 React/TypeScript 购物车的真实状态和交互缺陷。先运行现有 Vitest 复现失败，
检查组件与单元/E2E 用例后修改生产代码。随后必须依次执行 `npm test`、`npm run lint`、
`npm run build`、`npm run e2e`；任何失败都要继续诊断直至四项通过。最后用 Shell 执行 `git diff --`
审查最终修改，并在回答中准确列出真实命令结果。
"""
REACT_CONTINUE = (
    "继续上一轮未完成项：运行尚未完成的检查，修复真实失败，并用 `git diff --` 完成最终审查。"
)


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content).strip() + "\n", encoding="utf-8")


def _git_baseline(root: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Acceptance",
            "-c",
            "user.email=acceptance@example.invalid",
            "commit",
            "-qm",
            "acceptance baseline",
        ],
        cwd=root,
        check=True,
    )


def create_cpp_project(root: Path) -> None:
    root.mkdir(parents=True)
    _write(
        root / "CMakeLists.txt",
        """
        cmake_minimum_required(VERSION 3.20)
        project(packet_codec LANGUAGES CXX)
        set(CMAKE_CXX_STANDARD 17)
        add_executable(packet_codec src/main.cpp src/codec.cpp)
        target_include_directories(packet_codec PRIVATE src)
        enable_testing()
        add_test(
          NAME codec_roundtrip
          COMMAND packet_codec
            ${CMAKE_CURRENT_SOURCE_DIR}/samples/input.bin
            ${CMAKE_CURRENT_BINARY_DIR}/encoded.bin
            ${CMAKE_CURRENT_BINARY_DIR}/decoded.bin
        )
        """,
    )
    _write(
        root / "src" / "codec.h",
        """
        #pragma once
        #include <cstdint>
        #include <vector>

        std::vector<std::uint8_t> encode(const std::vector<std::uint8_t>& input);
        std::vector<std::uint8_t> decode(const std::vector<std::uint8_t>& input);
        """,
    )
    _write(
        root / "src" / "codec.cpp",
        """
        #include "codec.h"

        namespace { constexpr std::uint8_t kMask = 0x5A; }

        std::vector<std::uint8_t> encode(const std::vector<std::uint8_t>& input) {
            std::vector<std::uint8_t> output;
            output.reserve(input.size());
            for (const auto value : input) output.push_back(value ^ kMask);
            return output;
        }

        std::vector<std::uint8_t> decode(const std::vector<std::uint8_t>& input) {
            std::vector<std::uint8_t> output;
            output.reserve(input.size());
            // Defect: decoder uses a different mask, so the round trip is corrupt.
            for (const auto value : input) output.push_back(value ^ (kMask + 1));
            return output;
        }
        """,
    )
    _write(
        root / "src" / "main.cpp",
        """
        #include "codec.h"
        #include <filesystem>
        #include <fstream>
        #include <iostream>
        #include <iterator>
        #include <vector>

        static std::vector<std::uint8_t> read_file(const char* path) {
            std::ifstream stream(path, std::ios::binary);
            return {std::istreambuf_iterator<char>(stream), {}};
        }

        static void write_file(const char* path, const std::vector<std::uint8_t>& data) {
            std::ofstream stream(path, std::ios::binary);
            stream.write(reinterpret_cast<const char*>(data.data()), data.size());
        }

        int main(int argc, char** argv) {
            if (argc != 4) return 64;
            const auto input = read_file(argv[1]);
            const auto encoded = encode(input);
            const auto decoded = decode(encoded);
            write_file(argv[2], encoded);
            write_file(argv[3], decoded);
            std::cout << "input=" << input.size() << " encoded=" << encoded.size()
                      << " decoded=" << decoded.size() << std::endl;
            return input == decoded ? 0 : 2;
        }
        """,
    )
    samples = root / "samples"
    samples.mkdir()
    (samples / "input.bin").write_bytes(bytes(range(256)) * 8)
    _write(
        root / "README.md",
        """
        # Packet codec

        Configure with CMake and Ninja, build the executable, then run the CTest
        round-trip check. The decoded file must be byte-for-byte equal to input.bin.
        """,
    )
    _git_baseline(root)


def create_python_project(root: Path) -> None:
    root.mkdir(parents=True)
    _write(
        root / "pyproject.toml",
        """
        [project]
        name = "inventory-service"
        version = "0.1.0"
        requires-python = ">=3.12"

        [tool.pytest.ini_options]
        testpaths = ["tests"]
        """,
    )
    _write(root / "inventory" / "__init__.py", "")
    _write(
        root / "inventory" / "pricing.py",
        """
        from decimal import Decimal, ROUND_HALF_UP


        def invoice_total(unit_price: Decimal, quantity: int, tax_rate: Decimal) -> Decimal:
            subtotal = unit_price * quantity
            # Defect: tax is rounded before it is added to the subtotal.
            tax = (subtotal * tax_rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            return subtotal + tax
        """,
    )
    _write(
        root / "inventory" / "service.py",
        """
        from dataclasses import dataclass
        from decimal import Decimal

        from .pricing import invoice_total


        @dataclass
        class StockItem:
            sku: str
            available: int


        def reserve(item: StockItem, quantity: int) -> Decimal:
            if quantity <= 0:
                raise ValueError("quantity must be positive")
            if item.available < quantity:
                raise ValueError("insufficient stock")
            # Defect: successful reservations do not reduce available stock.
            return invoice_total(Decimal("19.99"), quantity, Decimal("0.075"))
        """,
    )
    _write(
        root / "inventory" / "cli.py",
        """
        from .service import StockItem, reserve


        item = StockItem("RADIO-1", 5)
        total = reserve(item, 2)
        print(f"total={total} remaining={item.available}")
        """,
    )
    _write(
        root / "tests" / "test_inventory.py",
        """
        from decimal import Decimal

        import pytest

        from inventory.pricing import invoice_total
        from inventory.service import StockItem, reserve


        def test_invoice_rounds_final_total_to_cents():
            assert invoice_total(Decimal("10.01"), 3, Decimal("0.0825")) == Decimal("32.51")


        def test_reserve_reduces_stock():
            item = StockItem("RADIO-1", 5)
            assert reserve(item, 2) == Decimal("42.98")
            assert item.available == 3


        def test_reserve_rejects_insufficient_stock_without_mutation():
            item = StockItem("RADIO-1", 1)
            with pytest.raises(ValueError, match="insufficient"):
                reserve(item, 2)
            assert item.available == 1
        """,
    )
    _write(
        root / "README.md",
        "# Inventory service\n\nRun `python -m pytest -q` and the CLI module.",
    )
    _git_baseline(root)


def create_react_project(root: Path, node_modules: Path) -> None:
    root.mkdir(parents=True)
    _write(root / ".gitignore", "node_modules\ndist\ntest-results\nplaywright-report")
    _write(
        root / "package.json",
        json.dumps(
            {
                "name": "acceptance-cart",
                "private": True,
                "type": "module",
                "scripts": {
                    "test": "vitest run",
                    "lint": "eslint .",
                    "build": "tsc --noEmit && vite build",
                    "e2e": "playwright test",
                    "dev": "vite",
                },
                "dependencies": {"@vitejs/plugin-react": "latest", "vite": "latest"},
                "devDependencies": {},
            },
            indent=2,
        ),
    )
    _write(
        root / "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "target": "ES2022",
                    "module": "ESNext",
                    "moduleResolution": "Bundler",
                    "jsx": "react-jsx",
                    "strict": True,
                    "skipLibCheck": True,
                    "types": ["vitest/globals"],
                },
                "include": ["src", "vite.config.ts"],
            },
            indent=2,
        ),
    )
    _write(
        root / "vite.config.ts",
        """
        import react from '@vitejs/plugin-react'
        import { defineConfig } from 'vitest/config'

        export default defineConfig({
          plugins: [react()],
          test: { environment: 'jsdom' },
        })
        """,
    )
    _write(
        root / "eslint.config.js",
        """
        import tseslint from 'typescript-eslint'
        export default tseslint.config({
          files: ['src/**/*.{ts,tsx}'],
          extends: [...tseslint.configs.recommended],
        })
        """,
    )
    _write(
        root / "index.html",
        '<div id="root"></div><script type="module" src="/src/main.tsx"></script>',
    )
    _write(
        root / "src" / "Cart.tsx",
        """
        import { useState } from 'react'

        export function Cart() {
          const [quantity, setQuantity] = useState(1)
          const unitPrice = 15
          // Defect: total ignores quantity and decrement permits an invalid zero quantity.
          const total = unitPrice
          return <main>
            <h1>Cart</h1>
            <button aria-label="decrement" onClick={() => setQuantity(quantity - 1)}>-</button>
            <output aria-label="quantity">{quantity}</output>
            <button aria-label="increment" onClick={() => setQuantity(quantity + 1)}>+</button>
            <p>Total: ¥{total}</p>
          </main>
        }
        """,
    )
    _write(
        root / "src" / "main.tsx",
        """
        import { createRoot } from 'react-dom/client'
        import { Cart } from './Cart'
        createRoot(document.getElementById('root')!).render(<Cart />)
        """,
    )
    _write(
        root / "src" / "Cart.test.tsx",
        """
        import { fireEvent, render, screen } from '@testing-library/react'
        import { expect, it } from 'vitest'
        import { Cart } from './Cart'

        it('updates total and never decrements below one', () => {
          render(<Cart />)
          fireEvent.click(screen.getByLabelText('increment'))
          expect(screen.getByText('Total: ¥30')).toBeTruthy()
          fireEvent.click(screen.getByLabelText('decrement'))
          fireEvent.click(screen.getByLabelText('decrement'))
          expect(screen.getByLabelText('quantity').textContent).toBe('1')
        })
        """,
    )
    _write(
        root / "playwright.config.ts",
        """
        import { defineConfig } from '@playwright/test'
        export default defineConfig({
          testDir: './e2e',
          webServer: { command: 'npm run dev -- --host 127.0.0.1 --port 4178', port: 4178 },
          use: { baseURL: 'http://127.0.0.1:4178' },
        })
        """,
    )
    _write(
        root / "e2e" / "cart.spec.ts",
        """
        import { expect, test } from '@playwright/test'
        test('cart total follows quantity', async ({ page }) => {
          await page.goto('/')
          await page.getByLabel('increment').click()
          await expect(page.getByText('Total: ¥30')).toBeVisible()
        })
        """,
    )
    try:
        (root / "node_modules").symlink_to(node_modules, target_is_directory=True)
    except OSError:
        subprocess.run(
            [
                "cmd",
                "/c",
                "mklink",
                "/J",
                str(root / "node_modules"),
                str(node_modules),
            ],
            check=True,
            capture_output=True,
        )
    _git_baseline(root)


def create_context_project(root: Path) -> None:
    root.mkdir(parents=True)
    _write(
        root / "README.md",
        "# Approval and context acceptance project\n\nAll commands use PowerShell 7.",
    )
    _git_baseline(root)


def create_rag_project(root: Path) -> None:
    root.mkdir(parents=True)
    _write(
        root / "src" / "policy.py",
        """
        MAX_RETRIES = 2
        RETRY_DELAY_MS = 100


        def audit_event(user_id: str, action: str) -> str:
            return f"user={user_id} action={action}"
        """,
    )
    _write(
        root / "README.md",
        "# Policy adapter\n\nCompare implementation constants with mounted standards.",
    )
    _git_baseline(root)
