import json
from collections import Counter
from urllib.request import Request, urlopen

from depositarai.extension import Form, Tool, ToolError

MODELS = ("model-a", "model-b", "model-c")


def ask(service, model, question):
    body = {
        "model": model,
        "messages": [{"role": "user", "content": question}],
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {service.key}",
    }
    address = f"{service.address}/chat/completions"
    request = Request(address, json.dumps(body).encode(), headers)
    with urlopen(request, timeout=8) as response:
        return json.load(response)["choices"][0]["message"]["content"]


class Vote(Tool):
    purpose = "Say whether a comment is praise or a complaint."
    seconds = 30

    class Input(Form):
        comment: str

    def run(self, request):
        service = self.services["models"]
        question = f"Say only praise or complaint: {request.comment}"
        votes = Counter(ask(service, model, question) for model in MODELS)
        [(word, count)] = votes.most_common(1)
        if count < 2:
            raise ToolError("the three models don't agree")
        return {"comment is": word, "votes": count}
