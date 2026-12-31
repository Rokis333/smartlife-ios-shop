#!/data/data/com.termux/files/usr/bin/bash
# Запускает termux-run.sh в фоне. Повторный запуск не создаст второй экземпляр.
export HOME=/data/data/com.termux/files/home
export PREFIX=/data/data/com.termux/files/usr
export PATH="$PREFIX/bin:$PATH"
export LD_LIBRARY_PATH="$PREFIX/lib"
export LANG=en_US.UTF-8

cd "$HOME/ios-shop-bot" || exit 1

if [ -f watchdog.pid ] && kill -0 "$(cat watchdog.pid)" 2>/dev/null; then
    echo "already running, pid $(cat watchdog.pid)"
    exit 0
fi

# Если старый процесс остался без pid-файла — не запускаем второй экземпляр
if "$PREFIX/bin/pgrep" -f "$HOME/ios-shop-bot/bot.py" >/dev/null 2>&1; then
    echo "bot.py already running"
    exit 0
fi

setsid nohup ./termux-run.sh >> watchdog.log 2>&1 < /dev/null &
echo $! > watchdog.pid
sleep 1
echo "started watchdog pid $(cat watchdog.pid)"
