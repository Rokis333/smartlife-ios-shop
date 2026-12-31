#!/data/data/com.termux/files/usr/bin/bash
# Запуск бота на Android (Termux) с автоперезапуском.
# Можно запускать вручную: ./termux-start.sh
# Для автозапуска при загрузке телефонa создайте скрипт в ~/.termux/boot/ (см. README).
export HOME=/data/data/com.termux/files/home
export PREFIX=/data/data/com.termux/files/usr
export PATH="$PREFIX/bin:$PATH"
export LD_LIBRARY_PATH="$PREFIX/lib"
export LANG=en_US.UTF-8
export TERM=xterm-256color
export PYTHONUTF8=1

cd "$HOME/ios-shop-bot" || exit 1
mkdir -p data
"$PREFIX/bin/termux-wake-lock" 2>/dev/null || true

while true; do
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] starting bot" >> bot.log
    "$PREFIX/bin/python3" -u bot.py >> bot.log 2>&1
    code=$?
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] bot exited with code=$code, restart in 5s" >> bot.log
    sleep 5
done
