"""スラッシュコマンドの名前と説明だけを置くファイル。処理は client.py の _register_commands にある。

- name: Discord で打つ名前。32文字まで。空白は使えず、英字は小文字にする。
- description: コマンドの候補に出る説明。1〜100文字。
- 左側の変数名（RESET など）は client.py から使うので、変えない。
"""

# /elf ○○ の「elf」の部分
ELF = {
    "name": "elf",
    "description": "エリとの会話の操作",
}

RESET = {
    "name": "reset",
    "description": "エリと新しく話し始める",
}

MEMORY = {
    "name": "memory",
    "description": "エリが覚えていることを見る・忘れてもらう",
}

MUTE = {
    "name": "mute",
    "description": "エリに静かにしてもらう",
}

UNMUTE = {
    "name": "unmute",
    "description": "エリにまたお話してもらう",
}

# /elf の付かないコマンド
UPDATE = {
    "name": "update",
    "description": "新しいコードがあれば更新してエリを再起動する",
}
