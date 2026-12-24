printf '%-8s %-6s %-9s %-4s %-5s %-4s %-4s %-8s %s\n' NODE ALIVE READ_ONLY SRO SOURCE IO SQL LAG GTID_EXECUTED
for n in $NODES; do
  if ! alive "$n"; then printf '%-8s %-6s\n' "$n" down; continue; fi
  ro=$(var "$n" read_only); sro=$(var "$n" super_read_only)
  src=$(replica_field "$n" Source_Host); io=$(replica_field "$n" Replica_IO_Running)
  sql=$(replica_field "$n" Replica_SQL_Running); lag=$(replica_field "$n" Seconds_Behind_Source)
  printf '%-8s %-6s %-9s %-4s %-7s %-4s %-4s %-8s %s\n' "$n" up "$ro" "$sro" "${src:--}" "${io:--}" "${sql:--}" "${lag:--}" "$(gtid_executed "$n")"
done
if pq "SELECT 1" >/dev/null; then
  echo
  echo "ProxySQL runtime_mysql_servers:"
  pq "SELECT hostgroup_id, hostname, status FROM runtime_mysql_servers ORDER BY hostgroup_id, hostname" | sed 's/^/  /'
fi
