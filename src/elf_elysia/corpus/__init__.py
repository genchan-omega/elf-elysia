"""話し言葉の収集・解析パイプライン。

処理の順番（elf-corpus run-all が上から順に実行する）:

1. fetch          動画・音声を取得する（yt-dlp またはローカルフォルダ）
2. separate       BGM と声を分離する（demucs。任意）
3. transcribe     文字起こしする（faster-whisper。GPU推奨）
4. speaker-filter 参照音声との類似度で、対象キャラの発話だけを選ぶ（speechbrain。GPU推奨）
5. analyze        語尾・一人称・特徴的な表現の頻度を数える
6. fewshot        プロンプトに入れる例文を選ぶ
7. export-tts     音声合成の学習データ（wav + esd.list）を書き出す

手作業で集めた台詞は import-lines で追加できる。
"""
