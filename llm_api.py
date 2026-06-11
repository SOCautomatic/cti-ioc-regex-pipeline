import requests
from openai import OpenAI
from typing import Dict, Any
import anthropic



def _openai_api(
    api_key: str,
    prompt: str,
    content: str,
    model: str,
    temperature: float
) -> Dict[str, Any]:
    url = "https://api.openai.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user",   "content": content}
        ]
    }
    r = requests.post(url, headers=headers, json=payload)
    r.raise_for_status()
    data = r.json()
    return {
        "id": data.get("id"),
        "content": data["choices"][0]["message"]["content"],
        "input_token": data["usage"]["prompt_tokens"],
        "output_token": data["usage"]["completion_tokens"]
    }

def _deepinfra_api(
    api_key: str,
    prompt: str,
    content: str,
    model: str,
    temperature: float
) -> Dict[str, Any]:
    url = "https://api.deepinfra.com/v1/openai/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user",   "content": content}
        ]
    }
    r = requests.post(url, headers=headers, json=payload)
    r.raise_for_status()
    data = r.json()

    return {
        "id": data.get("id"),
        "content": data["choices"][0]["message"]["content"],
        "input_token": data["usage"]["prompt_tokens"],
        "output_token": data["usage"]["completion_tokens"]
    }

def _deepseek_api(
    api_key: str,
    prompt: str,
    content: str,
    model: str,
    temperature: float
) -> Dict[str, Any]:
    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com")
    resp = client.chat.completions.create(
        model=model,
        temperature=temperature,
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user",   "content": content}
        ],
        stream=False
    )
    return {
        "id": resp.id,
        "content": resp.choices[0].message.content,

    }

def _claude_api(
    api_key: str,
    prompt: str,
    content: str,
    model: str,
    temperature: float,
    max_tokens: int = 1024,
    max_retries: int = 5,
) -> Dict[str, Any]:
    client = anthropic.Anthropic(
        api_key=api_key,
        max_retries=max_retries,      
    )

    params = {
        "model": model,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "messages": [{"role": "user", "content": content}],
    }
    if prompt:
        params["system"] = prompt

    resp = client.messages.create(**params)

    raw = getattr(resp, "content", "")
    if isinstance(raw, list):
        content_str = "".join(getattr(b, "text", "") for b in raw)
    else:
        content_str = raw

    usage = getattr(resp, "usage", None)
    return {
        "id":            getattr(resp, "id", None),
        "content":       content_str,
        "input_tokens":  getattr(usage, "input_tokens", None) if usage else None,
        "output_tokens": getattr(usage, "output_tokens", None) if usage else None,
    }




PROVIDERS = {
    "openai": _openai_api,
    "deepinfra":  _deepinfra_api,
    "deepseek": _deepseek_api,
    "claude": _claude_api,

}



def get_content(
    api_key: str,
    prompt: str,
    content: str,
    model: str,
    temperature: float,
    api: str = "openai",
) -> Dict[str, Any]:
    api = api.lower()
    if api not in PROVIDERS:
        raise ValueError(f"Unsupported API provider: {api!r}")
    return PROVIDERS[api](api_key, prompt, content, model, temperature)
