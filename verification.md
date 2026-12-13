# Протокол исследования

## Какая сборка разобрана

Корень MachineMaker — `%ProgramData%\Sprut Technology\SprutCAM\Version 19\MachineMaker`. Библиотеки для управляемого кода находятся в `MachineMaker_Data\Managed`. Нативную `OSDMaker.dll` брали из подкаталога самого MachineMaker. В `Bin64` основного SprutCAM есть одноимённая DLL.

| Файл относительно корня MachineMaker | SHA-256 |
|---|---|
| MachineMaker_Data/Managed/MachineCore.dll | EE2CAC92812E484EFB5FD934864408CE7FCEDD44538D717203B4037910797A48 |
| MachineMaker_Data/Managed/MachineCore.Math.dll | C9D653C21FA776DC35DD63FFD7C9F165566BD69AB03B27901492A7FC293C7FCE |
| MachineMaker_Data/Managed/Assembly-CSharp.dll | C23CA03C3B24DA86B1DA8117CB12E1CCE2F97A910394E6F0F5DBF0B22F0216C3 |
| OSDMaker/bin/OSDMaker.dll | E08F4E42C557ABC2C617A7528F4BF90F1253F0B0491643FF55A94725A7750464 |
| CHMaker/CHMaker.dll | 24AE439B4BDC290C3FC64792F50AC69FF8883E980FA255FB568412DDE187BB55 |
| MachineMakerAPI.exe | 1475420E4784DE18F2012561871240FAB764F0CCE584CC528902AEB1A47AAE94 |
| MachineMaker_Data/globalgamemanagers | 08F2C6E5CEE7CCC02C273FF9EB4CD15DCEC5B0A3C3EE564E6A485A2C98676741 |

## Ghidra и управляемые сборки

Ghidra 12.2 в headless-режиме импортировала обе нативные DLL и декомпилировала выбранные экспортированные функции. RVA отсчитывается от базы образа. Сигнатуры, восстановленные декомпилятором, сверялись с объявлениями делегатов в C#. Полные локальные проекты находятся в `%LOCALAPPDATA%\MachineModelResearch\ghidra\OSDMaker` и `…\ghidra\CHMaker`. В родительском каталоге лежат текстовые листинги. Использованный скрипт — [NativeExports.java](tools/NativeExports.java). [Официальная документация Ghidra](https://github.com/NationalSecurityAgency/ghidra).

| DLL | Функция | RVA | Наблюдение |
|---|---|---:|---|
| OSDMaker | Initialize | 0xD15680 | Создаёт общий объект, ограничивает допуск диапазоном 0…100 |
| OSDMaker | Clear | 0xD15830 | Очищает существующий объект |
| OSDMaker | Load | 0xD158C0 | Требует созданный контекст, передаёт ему путь, возвращает признак успеха |
| OSDMaker | ConvertTo | 0xD15A60 | Передаёт контексту выходной путь и признак упрощения |
| OSDMaker | ConvertToExplorer | 0xD15C50 | Передаёт каталог, ID модели и признак упрощения |
| OSDMaker | Finalize | 0xD15F10 | Сбрасывает глобальную ссылку и освобождает объект |
| OSDMaker | MergeOSDFiles | 0xD15FB0 | Передаёт строку JSON внутренней функции объединения |
| OSDMaker | GetProgress | 0xD16150 | Выбирает источник прогресса по состоянию |
| CHMaker | ConvexDecomposeMeshFromOSDFile | 0x2C7960 | При успехе записывает путь результата в выходной буфер |
| CHMaker | CancelDecompose | 0x2C7BB0 | Передаёт отмену текущему обработчику при его наличии |
| CHMaker | IsDecomposing | 0x2C7BD0 | Проверяет наличие текущего обработчика |

ILSpyCmd 11.2.0.10050 использован для `MachineCore.dll`, `Assembly-CSharp.dll` и `MachineMakerAPI.exe`. Локальные результаты находятся в `%LOCALAPPDATA%\MachineModelResearch\analysis`. В Git-папке находятся авторские описания и проверочные скрипты. Для поиска по листингам удобны имена `CADConverter`, `OSDWriter`, `CHFileReader`, `SaveMillMachineAssembly`, `MachineData.AddMachineNode`, `MatrixData.SetMatrixDataD`, `MachineSchemeSerializer`.

Повторный импорт OSDMaker в пустой каталог проектов из PowerShell 7 при настроенном Ghidra/JDK:

```powershell
$mm = "$env:ProgramData\Sprut Technology\SprutCAM\Version 19\MachineMaker"
$cache = "$env:LOCALAPPDATA\MachineModelResearch"
$env:JAVA_HOME = (Get-ChildItem "$cache/tools" -Directory -Filter 'jdk*' | Select-Object -First 1).FullName
$env:Path = "$env:JAVA_HOME\bin;$env:Path"
$work = New-Item -ItemType Directory (Join-Path $env:TEMP ("ghidra-mm19-" + [guid]::NewGuid()))
& "$cache/tools/ghidra_12.2_PUBLIC/support/analyzeHeadless.bat" $work.FullName Interop -import "$mm/OSDMaker/bin/OSDMaker.dll" -noanalysis -scriptPath (Resolve-Path ./tools).Path -postScript NativeExports.java "$work/exports.txt"
```

## Результаты испытаний на этом компьютере

| Испытание | Измеренный результат | Что проверяет |
|---|---|---|
| `OSDWriter.CreateOSDBytes` → `OSDReader.Read` | 419 байт, OSD v2, 3 вершины | Управляемая запись и обратное чтение собственной сетки вне Unity |
| Запись и чтение матрицы той же сетки | M[0,3] = 17 | Независимое перемещение локальной геометрии |
| XML одного линейного узла → штатный serializer → штатный reader | Корневой ID Probe, ссылка AxisXPos и SchemeContentHash прошли проверку | Сериализация и согласованность ссылки в тестовом дереве |
| Загрузка наследника AbstractMachine из установки | Для MCPProbe получено 34 непосредственных элемента, включая один Schema | Разрешение реального шаблона через MachineCore и путь к CAM |
| Обход `Version 19/Machines/Schemas` | 734 файла OSD v2, в 734 конец последней записи совпал с EOF | Заголовок и размеры команд по всему штатному каталогу |
| Штатный STEP `nist_ctc_05_asme1_ap203.stp` → нативный экспорт | JSON, 1 OSD размером 919 158 байт | Автономный вызов импортёра и разрешение имени детали из JSON |
| OSD того же STEP → CH, затем оба файла → читатели MachineCore | 24 950 вершин поверхностей, 201 линейный примитив, 475 привязок. CH v1, 66 375 байт, 64 оболочки в режиме pmLow | Данные CAD-экспортёра читаются, оболочки реально созданы |
| IMU-5X из каталога Machines/Schemas | 7 из 7 путей ImageFile ведут к существующим OSD | Связь реального XML с файлами комплекта |

Для тестов CAD использовалась копия входного файла во временном каталоге. При первом запуске рабочим каталогом был временный, а каталоги DLL задавались через загрузчик Python. `Load` вернул 0. Повторный запуск с корнем MachineMaker в качестве рабочего каталога **и** пополнением PATH процесса прошёл. Влияние каждого из двух изменений по отдельности не измерялось.

Команды из каталога с этим документом. Требуются PowerShell 7, Python 3 x64 и локальная установка MachineMaker. Каждый запуск создаёт свои временные результаты.

```powershell
./tools/Probe-Template.ps1
./tools/Probe-MachineCore.ps1
python ./tools/scan_osd.py "$env:ProgramData/Sprut Technology/SprutCAM/Version 19/Machines/Schemas"
$step = "$env:PUBLIC/Documents/SprutCAM/Version 19/Models/Turn_mill/nist_ctc_05_asme1_ap203.stp"
python ./tools/probe_native.py "$step"
# Подставить каталог, напечатанный probe_native.py.
./tools/Probe-MachineCore.ps1 -ExportFolder '<временный каталог>/export'
```

На исследованном компьютере, если команда `python` ведёт к псевдониму Windows Store, рабочий Python находится в `%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe`. Графическая проверка нового станка в SprutCAM, CAD-сборка из нескольких тел, численная сверка поворотных осей и проверка столкновений при движении в этот протокол не входят.

## Отдельная проверка многокомпонентной сборки

[audit_assembly.py](tools/audit_assembly.py) обходит все узлы `ConvertToExplorer`, включая узлы со своей геометрией и дочерними элементами одновременно. Готовое дерево можно проверить без запуска MachineMaker. Для нативного экспорта и генерации CH нужны Windows x64, установленный MachineMaker и доверенные файлы. Проверено в Python 3.12.

```powershell
# Из корня репозитория. Подставьте путь к своему STEP.
$cad = '.\endeffector.step'
python tools/audit_assembly.py $cad --export --ch-all > report.json
$code = $LASTEXITCODE
$report = Get-Content -LiteralPath report.json -Raw | ConvertFrom-Json
$report.counts
$report.errors
$report.ch | Group-Object status

# Повторный обход готового дерева без экспорта или создания CH
python tools/audit_assembly.py $report.tree_path

# CH только для выбранного файла. Параметр --ch можно повторять.
$model = ($report.nodes | Where-Object model_status -eq 'present' | Select-Object -First 1).Model
python tools/audit_assembly.py $report.tree_path --ch $model

# Синтетические проверки, без установки MachineMaker
python -B -m unittest discover -s tools -p 'test_audit_assembly.py'
```

По умолчанию нативные вызовы используют каталог MachineMaker 19. Для другой установки задайте `--machine-maker` с путём к корню MachineMaker. Ключ `--export` создаёт рабочую копию CAD. Для CH каждый выбранный OSD копируется в отдельный подкаталог. Каталоги `work_dir` и `ch_work_dir` остаются для проверки. Перед публикацией отчёта учтите, что он содержит локальные пути, имена узлов и сообщения конвертера.

- `nodes` сохраняет `Name` и `Model` для каждого вхождения. Поле `path` задаёт путь в исходном JSON, например `/Items/0/Items/2`. Для корня путь пустой. Повторные ссылки на один OSD остаются в дереве, CH строится один раз на файл. Путь к модели должен оставаться внутри каталога экспорта.
- `counts` различает число ссылок и число файлов. В `errors` для потерянной ссылки указаны `missing_osd`, путь узла и `Model`. Остальные узлы проверяются независимо. Обычный обход проверяет наличие файлов. Корректность геометрии и размещения требует отдельной сверки.
- `logs` и `errors` отражают строки, начинающиеся с `ERR:`, из журналов LogSTEP в каталоге экспорта и рядом с копией STEP. Строка с отступом из легенды пропускается. Для `ch` фиксируется путь к созданному файлу либо причина сбоя.
- Код возврата `0` означает завершение без замечаний, `2` — отчёт с диагностикой, `1` — невозможность закончить проверку. При ошибке преобразования проверьте `errors`, даже если дерево успело сохраниться.

### Контрольный опыт

Для `endeffector.step` из учебного архива MachineMaker `129936988-1.zip` (SHA-256 файла STEP `3d1222078ba204daa2f4111449c3d6f6b92e7b9a0c4b6b80ecceedbca599de0d`) выполнены отдельные запуски на установках СПРУТКАМ 19.10.0 и 20.4.0. В каждой получено 112 узлов, 34 разных OSD и 34 файла CH в режиме `pmLow`. В обоих запусках ожидается код `2`. Конвертер оставил в журнале два сообщения об ошибках, касающиеся схемы STEP и Unicode. Их наличие не позволяет считать импорт полностью проверенным.

Отдельно проверены все полученные CH через `audit_ch.decode` и штатный `CHFileReader`. Каждый способ дал по 2176 выпуклых оболочек на установку. Для отрицательного теста в копии экспорта пропущен первый OSD. Сценарий указал один узел с отсутствующим файлом и нашёл остальные 33. Совпадение числа оболочек не подтверждает точность формы или проверку столкновений в движении.
