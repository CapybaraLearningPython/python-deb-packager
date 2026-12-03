```bash
# 检验 OTA是否生效
bash -s -- saurus <<'EOS'
svc=$1
frag=$(timeout 5 systemctl show -p FragmentPath --value "$svc")
pkg=""
for p in "$(readlink -f "$frag")" "$frag" "/usr/lib/systemd/system/$svc.service" "/lib/systemd/system/$svc.service"; do
  pkg=$(timeout 10 dpkg-query -S "$p" 2>/dev/null | cut -d: -f1)
  [ -n "$pkg" ] && break
done
printf '服务      : %s\n' "$svc"
printf 'unit 路径 : %s\n' "$frag"
if [ -z "$pkg" ]; then
  echo '包        : <未找到，该 unit 不属于已安装的 deb>'
  echo '结论      : 旧部署（deploy.sh/手工），不受 dpkg 管理'
  exit 1
fi
status=$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null)
ver=$(dpkg-query -W -f='${Version}' "$pkg" 2>/dev/null)
printf '包/版本   : %s %s (%s)\n' "$pkg" "$ver" "$status"
if out=$(timeout 60 dpkg -V "$pkg" 2>&1); then vr=0; else vr=$?; fi
if [ "$vr" = 0 ]; then echo '文件校验  : 一致（dpkg -V 无差异）'
elif [ "$vr" = 124 ]; then echo '文件校验  : 超时（dpkg 锁被占用，稍后重试）'
else printf '文件校验  : 有差异: %s\n' "$(echo "$out" | head -3 | tr '\n' ' ')"; fi
act=$(timeout 5 systemctl show -p ActiveState --value "$svc")
inst=$(stat -c %Y "/var/lib/dpkg/info/$pkg.list" 2>/dev/null || echo 0)
start=$(date -d "$(timeout 5 systemctl show -p ExecMainStartTimestamp --value "$svc")" +%s 2>/dev/null || echo 0)
printf '服务状态  : %s\n' "$act"
printf '安装时间  : %s\n' "$(date -d "@$inst" '+%F %T' 2>/dev/null || echo unknown)"
printf '进程启动  : %s\n' "$(date -d "@$start" '+%F %T' 2>/dev/null || echo unknown)"
pid=$(timeout 5 systemctl show -p MainPID --value "$svc")
pp=$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | grep '^PYTHONPATH=' | cut -d= -f2-)
printf 'PYTHONPATH: %s\n' "${pp:-<无或不可读>}"
root=$(timeout 5 systemctl show -p WorkingDirectory --value "$svc")
if [ -n "$root" ] && [ -d "$root" ]; then
  extra=$(comm -23 <(find "$root" -type f ! -path '*/.venv/*' ! -path '*/__pycache__/*' -printf '%P\n' 2>/dev/null | sort) <(dpkg-query -L "$pkg" 2>/dev/null | sed "s#^$root/##" | sort) | head -5)
  n=$(printf '%s\n' "$extra" | grep -c . || true)
  printf '包外文件  : %s 个%s\n' "$n" "$( [ "$n" -gt 0 ] && echo ": $(echo "$extra" | tr '\n' ' ')" )"
fi
ok=1; why=""
[ "$status" = 'install ok installed' ] || { ok=0; why="$why dpkg状态异常;"; }
[ "$vr" = 0 ] || { ok=0; why="$why 文件校验未通过;"; }
[ "$act" = active ] || { ok=0; why="$why 服务未运行;"; }
case "$frag" in /etc/*) ok=0; why="$why unit来自/etc(被旧部署覆盖);";; /usr/lib/*|/lib/*) ;; *) ok=0; why="$why unit路径异常;";; esac
[ "$start" -ge "$inst" ] 2>/dev/null || { ok=0; why="$why 进程启动早于安装;"; }
if [ "$ok" = 1 ]; then echo '结论      : 更新已生效（/lib 新 unit、文件一致、安装后已重启）'; else echo "结论      : 有疑点:$why"; fi
EOS
```