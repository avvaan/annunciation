"""shop/ai_content.py with the Anthropic SDK mocked out — no request ever
leaves the machine. Adapted from St Nina's AIContentTests: the SEO fields
now come back as structured JSON text rather than a forced tool call."""
import json
from unittest.mock import patch

import anthropic
import httpx
from django.test import TestCase, override_settings

from shop import ai_content
from shop.ai_content import (
    FALLBACK_BETA,
    ProductAIError,
    generate_description,
    generate_seo,
    generate_slug,
    generate_title,
)

from .utils import FakeResponse, make_product

KEY = dict(SHOP_ANTHROPIC_API_KEY="test-key", SHOP_AI_MODEL="claude-sonnet-5-5")


def api_error(cls, status):
    request = httpx.Request("POST", "https://api.anthropic.invalid/v1/messages")
    return cls("boom", response=httpx.Response(status, request=request), body=None)


@override_settings(**KEY)
@patch("anthropic.Anthropic")
class AIContentTests(TestCase):
    def reply(self, client_cls, *texts, stop_reason="end_turn", beta=True):
        client = client_cls.return_value
        target = client.beta.messages.create if beta else client.messages.create
        target.return_value = FakeResponse(*texts, stop_reason=stop_reason)
        return target

    def test_generate_description_returns_claude_text(self, client_cls):
        create = self.reply(client_cls, "Писаная икона на липовой доске.\n\nДля домашнего иконостаса.")
        text = generate_description(make_product(name="Икона Казанской"), "старый текст")
        self.assertIn("липовой доске", text)
        client_cls.assert_called_once_with(api_key="test-key")
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs["model"], "claude-sonnet-5-5")
        self.assertEqual(kwargs["betas"], [FALLBACK_BETA])
        self.assertEqual(kwargs["fallbacks"], "default")
        self.assertEqual(kwargs["output_config"], {"effort": "low"})
        self.assertNotIn("thinking", kwargs)
        self.assertNotIn("temperature", kwargs)
        self.assertIn("старый текст", kwargs["messages"][0]["content"])
        self.assertIn("Write in: Russian", kwargs["messages"][0]["content"])

    def test_english_is_asked_for_in_english(self, client_cls):
        create = self.reply(client_cls, "A hand-painted icon.")
        product = make_product(name_ru="Икона", name_en="Icon")
        generate_description(product, language="en")
        content = create.call_args.kwargs["messages"][0]["content"]
        self.assertIn("Product name: Icon", content)
        self.assertIn("Write in: English", content)

    @override_settings(SHOP_AI_MODEL="claude-haiku-4-5")
    def test_a_model_without_the_fallback_beta_gets_a_plain_request(self, client_cls):
        create = self.reply(client_cls, "Текст.", beta=False)
        generate_description(make_product())
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs["model"], "claude-haiku-4-5")
        self.assertNotIn("betas", kwargs)
        self.assertNotIn("fallbacks", kwargs)
        client_cls.return_value.beta.messages.create.assert_not_called()

    def test_generate_description_empty_response_raises(self, client_cls):
        self.reply(client_cls, "  ")
        with self.assertRaises(ProductAIError):
            generate_description(make_product())

    def test_a_refusal_is_reported_not_returned(self, client_cls):
        self.reply(client_cls, "", stop_reason="refusal")
        with self.assertRaisesMessage(ProductAIError, "отказался"):
            generate_description(make_product())

    def test_generate_seo_returns_fields_from_structured_output(self, client_cls):
        create = self.reply(client_cls, json.dumps({
            "seo_title": "Икона Казанской Божией Матери",
            "seo_description": "Писаная икона для домашнего иконостаса или в подарок.",
            "seo_keywords": "икона, казанская икона, православная икона",
        }, ensure_ascii=False))
        seo = generate_seo(make_product())
        self.assertEqual(seo["seo_title"], "Икона Казанской Божией Матери")
        self.assertIn("казанская икона", seo["seo_keywords"])
        output_format = create.call_args.kwargs["output_config"]["format"]
        self.assertEqual(output_format["type"], "json_schema")
        self.assertEqual(set(output_format["schema"]["required"]),
                         {"seo_title", "seo_description", "seo_keywords"})
        self.assertNotIn("tool_choice", create.call_args.kwargs)

    def test_generate_seo_trims_to_the_field_lengths(self, client_cls):
        self.reply(client_cls, json.dumps({"seo_title": "Т" * 200, "seo_description": "О",
                                           "seo_keywords": "к"}))
        self.assertEqual(len(generate_seo(make_product())["seo_title"]), 70)

    def test_generate_seo_without_json_raises(self, client_cls):
        self.reply(client_cls, "oops")
        with self.assertRaises(ProductAIError):
            generate_seo(make_product())

    def test_generate_title_strips_quotes(self, client_cls):
        self.reply(client_cls, "«Икона Казанской Божией Матери»")
        self.assertEqual(generate_title(make_product(name="икона")), "Икона Казанской Божией Матери")

    def test_generate_title_empty_response_raises(self, client_cls):
        self.reply(client_cls, "  ")
        with self.assertRaises(ProductAIError):
            generate_title(make_product())

    def test_generate_slug_is_slugified(self, client_cls):
        self.reply(client_cls, "Kazan Icon of the Mother of God!")
        self.assertEqual(generate_slug(make_product(), title="Казанская икона"),
                         "kazan-icon-of-the-mother-of-god")

    def test_generate_slug_empty_response_raises(self, client_cls):
        self.reply(client_cls, "   ")
        with self.assertRaises(ProductAIError):
            generate_slug(make_product())

    def test_api_errors_become_messages_for_the_admin(self, client_cls):
        create = client_cls.return_value.beta.messages.create
        for exc, words in (
            (api_error(anthropic.AuthenticationError, 401), "не подошёл"),
            (api_error(anthropic.RateLimitError, 429), "Слишком много"),
            (api_error(anthropic.InternalServerError, 500), "500"),
            (anthropic.APIConnectionError(request=httpx.Request("POST", "https://x.invalid")),
             "связаться"),
        ):
            create.side_effect = exc
            with self.subTest(type(exc).__name__), self.assertRaisesMessage(ProductAIError, words):
                generate_description(make_product(name=f"Товар {words}"))


class AIDisabledTests(TestCase):
    @override_settings(SHOP_ANTHROPIC_API_KEY="")
    def test_without_a_key_it_is_off_and_never_calls_out(self):
        self.assertFalse(ai_content.is_enabled())
        with patch("anthropic.Anthropic") as client_cls, self.assertRaises(ProductAIError):
            generate_description(make_product())
        client_cls.assert_not_called()

    @override_settings(SHOP_ANTHROPIC_API_KEY="k", SHOP_AI_MODEL="")
    def test_the_default_model(self):
        self.assertEqual(ai_content._model(), "claude-sonnet-5-5")
