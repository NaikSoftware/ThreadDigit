# ThreadDigit та EmbroiderAnything

[22 пари у 3D](compare.html) · [PDF](compare.pdf) · [CSV для двох алгоритмів](stitch-stats.csv) · [Схеми, маски й палітри](patterns.zip)

[Гібрид для складних фактур](learned_guide.md): за замовчуванням у Python-спайку, якщо є зареєстрована підказка і план не додає обрізок чи змін нитки.

Для інтерактивного перегляду завантажте `compare.html` через **Download raw file** на GitHub і відкрийте файл у браузері. Усі зображення вже всередині. Стрілки ← і → перемикають семпли.

Ліворуч hand_stitch, ширина 120 мм. Праворуч [фінальний алгоритм авторів](https://github.com/rbischof/EmbroiderAnything/tree/7159a1a965c2e053ffd37a68be9244db49343b28) з DINOv3, AnyUp та Depth Anything V2. У режимі «Як у статті» довша сторона 99 мм, кадр за маскою, поле 5%, сітка 1301, кольори без обмежень. Обидві сторони показані в Mitsuba 3. У hand_stitch немає висоти шарів, тому його траєкторії показано одним шаром. Фізичної перевірки не проводили.

Попередній тест використовував спрощений Lab, сталу глибину, сітку 501 і палітру hand_stitch. Він непридатний для оцінки повної версії. [Стаття](https://arxiv.org/html/2612.17744v1#A1.SS3) розділяє цифрові приклади й фізичні вишивки. [Для фізичних зразків](https://arxiv.org/html/2612.17744v1#S4.SS4) доступні 96 котушок. У вкладці «Ваша палітра» доступні лише кольори hand_stitch за тих самих 99 мм. [Дані по палітрах](checks/palette.csv) охоплюють усі 22 зображення. Додаткові незавершені прогони зі зміною розміру та набору котушок не входять до результатів.

CSV містить явні обрізки до запису в машинний формат, унікальні RGB8 і довжини ненульових стібків між послідовними проколами. Зміни нитки та стрибки обраховано окремо. Медіана середніх довжин за 22 схемами дає 2,00 і 1,12 мм. Середнє за всіма стібками дає 2,00 і 1,14 мм. LPIPS та ΔE76 обчислено на плоскій растеризації за [методикою авторів](https://arxiv.org/html/2612.17744v1#S4.SS1).

[Перевірка шести прикладів UHRSD](controls.csv) · [Перевірка імпорту](checks/bridge.csv) · [Середовище та контрольний запуск](checks/verified.json)

[PR №5](https://github.com/NaikSoftware/ThreadDigit/pull/5) імпортує готову схему. Для кожного фінального NPZ ліміт кольорів імпортера піднято до фактичного значення. Геометрію й RGB перевірено у Flutter. SVG позначає кожну полілінію для обрізання, а Flutter не передає ці позначки у StitchSequence. Для статистики праворуч використано машинні команди авторів.

## Повторення на CPU

Команди запускаються з цього каталогу в окремому Python-середовищі з CPU-версіями torch і torchvision. Версії записано у checks/verified.json. Для рендерингу потрібен LLVM. При першому запуску LPIPS отримує AlexNet через torchvision. Скрипти перевіряють контрольні суми моделей і тестових даних. Ваги й фото UHRSD не входять до архіву.

```bash
git clone https://github.com/rbischof/EmbroiderAnything ea
git -C ea checkout 7159a1a965c2e053ffd37a68be9244db49343b28
git clone https://github.com/wimmerth/anyup anyup
git -C anyup checkout 351807a9c4287368732cc247f26c7c81c9139af4
python -m pip install -e './ea[render]' einops pyarrow onnx onnxruntime
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=4 NUMBA_NUM_THREADS=2
python checks/fetch_reference.py refs bananas
python checks/dino_weights.py weights --download --compare refs/bananas/photo.jpg
python checks/run_cpu.py --upstream ea --anyup anyup --weights weights --image refs/bananas/photo.jpg --mask refs/bananas/mask.png --out repeat --test-features --render
python checks/check_reference.py repeat/fields.npz refs/bananas --upstream ea
python checks/stitch_stats.py --upstream ea repeat/pattern.npz
```

Для тестів проєкту використовуйте оригінали з [каталогу семплів](https://github.com/NaikSoftware/ThreadDigit/tree/2688aaddcb954cf9147bd15c5d4e4ee199a0b1cb/spike/hand_stitch/samples) та маски відповідних підкаталогів patterns.zip. Для фінальної версії не передавайте параметр `--palette`. Зміни порядку паралельних обчислень можуть змінити трасування. В окремому повторі для бананів збіглися SHA-256 обох вихідних NPZ.

## Перевірка імпорту всіх 22 схем

З кореня репозиторію виконайте ці команди з Flutter і Python 3.10+ з NumPy. Для цієї перевірки достатньо готових схем з архіву. Ваги моделей не потрібні.

```bash
comparison=spike/hand_stitch/comparison
work=$(mktemp -d)
python -m zipfile -e "$comparison/patterns.zip" "$work/patterns"
python "$comparison/checks/prepare_cases.py" "$work/cases" "$work"/patterns/*/pattern.npz
EA_CASES="$work/cases" flutter test "$comparison/checks/bridge_geometry_test.dart"
```
