
8052305715

python - <<'PY'
import json

from services.scene_monitor import (
    construir_escena_semantica,
)

chat_id = "8052305715"

scene = construir_escena_semantica(chat_id)

print(
    json.dumps(
        scene,
        indent=2,
        ensure_ascii=False,
        default=str,
    )
)
PY