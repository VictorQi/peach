-- 合成播放库的 Windows 逻辑快照。恢复时仅选择样片名称并填写字节数。
INSERT INTO asset(id, location, path, name, medium, duration, width, height, has_audio, size)
SELECT 1, 'local', path, name, 'video', 12, 768, 576, 1, :size
FROM (
    SELECT 'B:\Movies\fourthmovie.mp4' AS path, 'fourthmovie.mp4' AS name
    UNION ALL SELECT 'B:\Movies\PCHX-702.mp4', 'PCHX-702.mp4'
    UNION ALL SELECT 'B:\Movies\865TEST-03201-javgg.net.mp4', '865TEST-03201-javgg.net.mp4'
)
WHERE name = :name;
