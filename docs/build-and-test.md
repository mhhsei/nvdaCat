## 測試

* 環境：Python 3.11（與 NVDA 內建版本無關，只用來跑單元測試）。
* 指令（在專案根目錄執行）：`python -m unittest discover -s tests -p "test_*.py"`
* 測試檔：`tests/test_nvda_cat.py`，會自動把 `globalPlugins/` 加入 `sys.path`，不需安裝 NVDA。
* 判定：輸出最後一行為 `OK` 才算通過。PowerShell 可能因 unittest 寫入 stderr 而顯示 exit code 1，以 `OK` 為準。

## 打包與發布

1. 先更新 `manifest.ini` 的 `version`（語意化版本：新功能升次版號，修 bug 升修訂號）。
2. 跑完測試並確認 `OK`。
3. 用 Python 產出 `nvdaCat-<版本>.nvda-addon`（zip 格式，路徑分隔符必須是 `/`，所以不用 PowerShell 的 `Compress-Archive`；指令內用 `\x22` 代替雙引號，因為 Windows PowerShell 5.1 會吃掉 `python -c` 裡的雙引號）：

```
python -c "import zipfile,pathlib,re;v=re.search(r'version = \x22(.+?)\x22',pathlib.Path('manifest.ini').read_text(encoding='utf-8')).group(1);z=zipfile.ZipFile(f'nvdaCat-{v}.nvda-addon','w',zipfile.ZIP_DEFLATED);z.write('manifest.ini');[z.write(p,p.as_posix()) for p in sorted(pathlib.Path('globalPlugins').rglob('*')) if p.is_file() and '__pycache__' not in p.parts and p.name not in ('nvdaCat_save.json','nvdaCat_events.log')];z.close();print(v)"
```

4. 包內只能有：`manifest.ini`、`globalPlugins/nvdaCat/*.py`、`globalPlugins/nvdaCat/sounds/`。
5. 絕不可打包：`__pycache__/`、個人存檔 `nvdaCat_save.json`、事件紀錄 `nvdaCat_events.log`。

> 注意：v1.6.2 以前的安裝包曾誤含 `nvdaCat_save.json` 與 `__pycache__`，新安裝的使用者會直接拿到開發者的貓咪進度。
