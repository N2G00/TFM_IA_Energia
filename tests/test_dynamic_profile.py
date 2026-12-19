
123456789

python - <<'PY'
import json

from services.scene_monitor import (
    construir_escena_semantica,
)

chat_id = "123456789"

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