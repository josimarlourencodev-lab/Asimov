import json
import math
import tempfile
import unittest
from pathlib import Path

from asimovbot import config, protocol
from asimovbot.plugins import configschema, controlplane, json5, manifest as manifest_mod
from asimovbot.plugins import path as path_mod
from asimovbot.plugins import namespace, policy, provider


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def test_required_fields_and_reserved_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "openclaw.plugin.json"
            path.write_text(json.dumps({"id": "", "configSchema": {}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                manifest_mod.load_openclaw(directory, path.name, self.cfg)

            path.write_text(json.dumps({"id": "echo", "configSchema": {}}), encoding="utf-8")
            self.assertEqual(manifest_mod.load_openclaw(directory, path.name, self.cfg)["id"], "echo")

            path.write_text(json.dumps({"id": "core", "configSchema": {}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                manifest_mod.load_openclaw(directory, path.name, self.cfg)

    def test_validate_declared(self):
        declared = {"contracts": {"tools": ["echo"]}}
        manifest_mod.validate_declared(["echo"], declared)
        with self.assertRaises(ValueError):
            manifest_mod.validate_declared([], declared)
        with self.assertRaises(ValueError):
            manifest_mod.validate_declared(["echo", "extra"], declared)

    def test_apply_defaults(self):
        runtime = {}
        manifest_mod.apply_defaults(runtime, self.cfg)
        self.assertEqual(runtime["kind"], "python")
        self.assertEqual(runtime["manifest"], "openclaw.plugin.json")

    def test_rejects_invalid_config_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "openclaw.plugin.json"
            path.write_text(json.dumps({"id": "echo", "configSchema": {"type": "array"}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "configSchema.type"):
                manifest_mod.load_openclaw(directory, path.name, self.cfg)

    def test_tool_names_use_original_mcp_names(self):
        descriptors = [{"name": "mcp-echo__echo"}]
        self.assertEqual(
            manifest_mod.tool_names(descriptors, {"mcp-echo__echo": "echo"}),
            ["echo"],
        )

    def test_apply_metadata_uses_original_mcp_names(self):
        descriptors = [{"name": "mcp-echo__echo", "description": "MCP echo"}]
        openclaw = {"toolMetadata": {"echo": {"replaySafe": True, "loading": "eager"}}}
        result = provider.apply_metadata(descriptors, openclaw, self.cfg, {"mcp-echo__echo": "echo"})
        self.assertEqual(result[0]["name"], "mcp-echo__echo")
        self.assertTrue(result[0]["replaySafe"])
        self.assertEqual(result[0]["loading"], "eager")

    def test_explicit_false_metadata_is_preserved_over_defaults(self):
        self.cfg["tool_policy"]["default_replay_safe"] = True
        descriptors = [{"name": "echo", "description": "Echo"}]
        openclaw = {"toolMetadata": {"echo": {
            "optional": False, "sideEffecting": False, "replaySafe": False,
        }}}
        result = provider.apply_metadata(descriptors, openclaw, self.cfg)
        self.assertIs(result[0]["optional"], False)
        self.assertIs(result[0]["sideEffecting"], False)
        self.assertIs(result[0]["replaySafe"], False)
        self.assertEqual(result[0]["loading"], "always")

    def test_new_openclaw_tool_skips_empty_non_booleans(self):
        tool = protocol.new_openclaw_tool(
            "echo", "Echo", None, {"optional": False, "loading": "", "workspaceAccess": None}
        )
        self.assertIs(tool["optional"], False)
        self.assertNotIn("loading", tool)
        self.assertNotIn("workspaceAccess", tool)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.cfg["tool_policy"]["deny"] = ["blocked"]
        self.cfg["tool_policy"]["allow"] = ["echo", "optional"]
        self.manifest = {"contracts": {"tools": ["echo", "optional"]}}

    def test_can_expose(self):
        self.assertTrue(policy.can_expose({"name": "echo"}, self.manifest, self.cfg))
        self.assertFalse(policy.can_expose({"name": "blocked"}, self.manifest, self.cfg))
        self.assertFalse(policy.can_expose({"name": "other"}, self.manifest, self.cfg))
        self.assertFalse(policy.can_expose({"name": "undeclared"}, self.manifest, self.cfg))

    def test_optional_allow_can_be_disabled(self):
        self.cfg["tool_policy"]["optional_allow"] = False
        self.assertFalse(policy.can_expose({"name": "optional", "optional": True}, self.manifest, self.cfg))

    def test_mcp_can_expose_checks_declared_original_and_policy_exposed(self):
        manifest = {"contracts": {"tools": ["echo"]}}
        descriptor = {"name": "mcp-echo__echo"}
        names = {"mcp-echo__echo": "echo"}
        self.cfg["tool_policy"]["allow"] = ["mcp-echo__echo"]
        self.assertTrue(policy.can_expose(descriptor, manifest, self.cfg, names))
        self.cfg["tool_policy"]["deny"] = ["mcp-echo__echo"]
        self.assertFalse(policy.can_expose(descriptor, manifest, self.cfg, names))


class PathTests(unittest.TestCase):
    def test_resolve_args_keeps_flags_and_resolves_local_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "bridge.mjs").write_text("// ponte", encoding="utf-8")
            self.assertEqual(
                path_mod.resolve_args(directory, ["-m", "asimovbot.plugin_echo", "bridge.mjs"]),
                ["-m", "asimovbot.plugin_echo", str(directory / "bridge.mjs")],
            )


class ControlPlaneTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def test_inspect_summarizes_declared_capabilities(self):
        manifest = {
            "id": "echo-tool",
            "name": "Echo Tool",
            "version": "0.1.0",
            "categories": ["other"],
            "contracts": {
                "tools": ["echo"],
                "hooks": ["before_tool_call"],
                "providers": ["openai"],
                "channels": [],
            },
            "activation": {"onStartup": True, "events": ["ready"]},
        }
        summary = controlplane.inspect(manifest, self.cfg)
        self.assertEqual(summary["id"], "echo-tool")
        self.assertEqual(summary["name"], "Echo Tool")
        self.assertEqual(summary["categories"], ["other"])
        self.assertEqual(summary["contracts"]["hooks"], ["before_tool_call"])
        self.assertEqual(summary["activation"], {"onStartup": True, "events": ["ready"]})
        self.assertEqual(summary["unsupported"], [])

    def test_lists_unknown_contracts_as_unsupported(self):
        manifest = {
            "id": "echo-tool",
            "contracts": {"sessions": ["persist"], "channels": []},
        }
        self.assertEqual(controlplane.inspect(manifest, self.cfg)["unsupported"], ["sessions"])

    def test_rejects_malformed_declarations(self):
        base = {"id": "echo-tool"}
        cases = [
            {**base, "contracts": {"tools": "echo"}},
            {**base, "contracts": {"tools": ["echo", "echo"]}},
            {**base, "activation": {"onStartup": "sim"}},
            {**base, "categories": "other"},
            {**base, "version": 1},
        ]
        for manifest in cases:
            with self.subTest(manifest=manifest), self.assertRaises(ValueError):
                controlplane.inspect(manifest, self.cfg)


class ConfigSchemaTests(unittest.TestCase):
    def setUp(self):
        self.schema = {
            "type": "object",
            "properties": {
                "prefix": {"type": "string", "default": ">"},
                "retries": {"type": "integer", "default": 2},
                "mode": {"type": "string", "enum": ["leve", "completo"]},
            },
            "required": ["mode"],
            "additionalProperties": False,
        }

    def test_applies_defaults_and_validates_required(self):
        result = configschema.validate_config({"mode": "leve"}, self.schema)
        self.assertEqual(result, {"prefix": ">", "retries": 2, "mode": "leve"})
        with self.assertRaisesRegex(ValueError, "config obrigatório ausente"):
            configschema.validate_config({}, self.schema)

    def test_rejects_wrong_type_enum_and_extra_keys(self):
        with self.assertRaisesRegex(ValueError, "tipo inválido em retries"):
            configschema.validate_config({"mode": "leve", "retries": True}, self.schema)
        with self.assertRaisesRegex(ValueError, "valor fora do enum em mode"):
            configschema.validate_config({"mode": "outro"}, self.schema)
        with self.assertRaisesRegex(ValueError, "propriedade não permitida"):
            configschema.validate_config({"mode": "leve", "extra": 1}, self.schema)

    def test_rejects_invalid_schema(self):
        with self.assertRaisesRegex(ValueError, "configSchema.type"):
            configschema.validate_schema({"type": "array"})
        with self.assertRaisesRegex(ValueError, "tipo não suportado"):
            configschema.validate_schema({"properties": {"x": {"type": "desconhecido"}}})
        with self.assertRaisesRegex(ValueError, "campo obrigatório sem definição"):
            configschema.validate_schema({"required": ["x"], "additionalProperties": False})

class Json5Tests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def test_loads_json5_features(self):
        text = """// manifesto do plugin
        {
          /* bloco de comentario */
          id: 'echo-tool',
          configSchema: {type: 'object', properties: {},},
          contracts: {tools: ['echo',],},
          ativo: true,
          quantidade: 3,
          url: 'https://exemplo.com/a,b',
        }
        """
        result = json5.loads(text)
        self.assertEqual(result["id"], "echo-tool")
        self.assertEqual(result["contracts"]["tools"], ["echo"])
        self.assertEqual(result["configSchema"], {"type": "object", "properties": {}})
        self.assertIs(result["ativo"], True)
        self.assertEqual(result["quantidade"], 3)
        self.assertEqual(result["url"], "https://exemplo.com/a,b")

    def test_loads_hex_nan_infinity_unicode_and_multiline_strings(self):
        text = r"""{
          // números
          hex: 0xFF,
          neg: -0x1a,
          sinal: +42,
          ponto: .5,
          fim: 5.,
          exp: 1e+3,
          nan: NaN,
          inf: Infinity,
          ninf: -Infinity,
          pinf: +Infinity,
          // identificadores Unicode
          café: "sim",
          Δ: 1,
          nome_ç: 2,
          // strings multilinha e escapes
          continuacao: "linha1\
             linha2",
          quebra: "linha1
linha2",
          escape: "\x41\v\0\'\/",
          aspas: "diz \"oi\"",
          crlf: "a
b",
        }
        """
        result = json5.loads(text)
        self.assertEqual(result["hex"], 255)
        self.assertEqual(result["neg"], -26)
        self.assertEqual(result["sinal"], 42)
        self.assertEqual(result["ponto"], 0.5)
        self.assertEqual(result["fim"], 5)
        self.assertEqual(result["exp"], 1000.0)
        self.assertTrue(math.isnan(result["nan"]))
        self.assertTrue(math.isinf(result["inf"]) and result["inf"] > 0)
        self.assertTrue(math.isinf(result["ninf"]) and result["ninf"] < 0)
        self.assertTrue(math.isinf(result["pinf"]) and result["pinf"] > 0)
        self.assertEqual(result["café"], "sim")
        self.assertEqual(result["Δ"], 1)
        self.assertEqual(result["nome_ç"], 2)
        self.assertEqual(result["continuacao"], "linha1             linha2")
        self.assertEqual(result["quebra"], "linha1\nlinha2")
        self.assertEqual(result["escape"], "A\x0b\x00'/")
        self.assertEqual(result["aspas"], 'diz "oi"')
        self.assertEqual(result["crlf"], "a\nb")

    def test_rejects_invalid_json5_numbers_and_escapes(self):
        for text in (
            "{ x: 0x }",
            "{ x: 1e }",
            "{ x: +NaN }",
            "{ x: 12abc }",
            r"{ x: '\q' }",
            r"{ x: '\08' }",
            r"{ x: '\xZZ' }",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                json5.loads(text)

    def test_load_openclaw_accepts_json5(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "openclaw.plugin.json").write_text(
                "{ // comentario\n id: 'echo', configSchema: {}, contracts: {tools: ['echo',],}, }",
                encoding="utf-8",
            )
            result = manifest_mod.load_openclaw(directory, "openclaw.plugin.json", self.cfg)
            self.assertEqual(result["id"], "echo")
            self.assertEqual(result["contracts"]["tools"], ["echo"])

    def test_manifest_with_full_json5_and_composed_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "openclaw.plugin.json").write_text(
                """{
                  // manifesto com JSON5 completo
                  id: 'echo-json5',
                  configSchema: {
                    type: 'object',
                    $defs: {
                      porta: { type: 'integer', minimum: 1, maximum: 65535 },
                    },
                    properties: {
                      café: { type: 'string', pattern: '^[a-z]+$', default: 'ok' },
                      alvo: { oneOf: [{ $ref: '#/$defs/porta' }, { type: 'string', pattern: '^https?://' }] },
                      tentativas: { type: 'integer', default: 0x3 },
                    },
                    required: ['alvo'],
                    additionalProperties: false,
                  },
                  contracts: { tools: ['echo',], },
                }
                """,
                encoding="utf-8",
            )
            manifest = manifest_mod.load_openclaw(directory, "openclaw.plugin.json", self.cfg)
            self.assertEqual(manifest["id"], "echo-json5")
            self.assertEqual(manifest["configSchema"]["properties"]["tentativas"]["default"], 3)
            result = configschema.validate_config(
                {"alvo": "http://local"}, manifest["configSchema"], self.cfg
            )
            self.assertEqual(result, {"café": "ok", "alvo": "http://local", "tentativas": 3})
            with self.assertRaisesRegex(ValueError, "oneOf"):
                configschema.validate_config({"alvo": 70000}, manifest["configSchema"], self.cfg)

    def test_rejects_malformed_json5(self):
        with self.assertRaises(ValueError):
            json5.loads("{ id: 'echo' /* sem fechar")
        with self.assertRaises(ValueError):
            json5.loads("{ id: 'echo }")


class NamespaceTests(unittest.TestCase):
    def test_mcp_naming_and_limits(self):
        cfg = config.load()
        name = namespace.mcp_tool_name("meu-server", "minha_tool", cfg)
        self.assertEqual(name, "meu-server__minha_tool")
        long_name = namespace.mcp_tool_name("a" * 100, "tool", cfg)
        self.assertLessEqual(len(long_name), cfg["mcp"]["name_max_chars"])
        self.assertEqual(namespace.unique_name("x", {"x": 0}), "x1")


if __name__ == "__main__":
    unittest.main()
