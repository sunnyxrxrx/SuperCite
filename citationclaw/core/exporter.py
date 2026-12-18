import json
import pandas as pd
from pathlib import Path
from typing import Callable

from . import scholar_tiers


def _is_truthy(val):
    """Parse a value that may be bool, str, or other type into a boolean."""
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.lower() not in ('false', '0', 'nan', 'none', '')
    return bool(val)


class ResultExporter:
    def __init__(self, log_callback: Callable):
        """
        结果导出器

        Args:
            log_callback: 日志回调函数
        """
        self.log_callback = log_callback

    def highlight_renowned_scholar(self, flattened, renowned_scholar_excel_outputs, extra_profiles=None):
        ## 标记学者
        def tag_scholar(df):
            """Tag scholar tier via the shared taxonomy (see scholar_tiers.py)."""

            for idx, row in df.iterrows():
                if row.get('IdentityStatus') == 'pending':
                    df.at[idx, '两院院士/其他院士/Fellow'] = '待核验'
                    continue
                titles = str(row.get('Title', '') or '')
                job = str(row.get('Job', '') or '')
                tag = scholar_tiers.classify_titles([t for t in titles.split('/') if t.strip()])
                if tag == scholar_tiers.UNRANKED and job.strip():
                    tag = scholar_tiers.classify_position(job, str(row.get('Institution', '') or ''))
                df.at[idx, '两院院士/其他院士/Fellow'] = tag
            return df

        ## 转换df，找到大佬级别
        scholar_df = []
        for d in flattened:
            # 自引论文不纳入知名学者统计
            if _is_truthy(d.get('Is_Self_Citation', False)):
                continue
            paper_title = d.get('Paper_Title', '')
            paper_year = d.get('Paper_Year', '')
            paper_link = d.get('Paper_Link', '')
            paper_citation = d.get('Citations', 0)
            formated_renowned_scholars = d.get('Formated Renowned Scholar', [])
            if not isinstance(formated_renowned_scholars, list):
                formated_renowned_scholars = []
            for scholar in formated_renowned_scholars:
                # Support both Chinese keys (v1 legacy) and English keys (v2 new pipeline)
                name = scholar.get('name', '') or scholar.get('姓名', '')
                if name != '':
                    scholar_df.append({
                        'Name': name,
                        'Institution': scholar.get('institution', '') or scholar.get('机构', ''),
                        'Country': scholar.get('country', '') or scholar.get('国家', ''),
                        'Job': scholar.get('position', '') or scholar.get('职务', ''),
                        'Title': scholar.get('titles', '') or scholar.get('荣誉称号', ''),
                        'IdentityStatus': scholar.get('match_status', ''),
                        'HonorSources': scholar.get('source_urls', ''),
                        'PaperTitle': paper_title,
                        'PaperCitations': paper_citation,
                        'PaperYear': paper_year,
                        'PaperLink': paper_link,
                        'CitingPaper': d.get('Citing_Paper', ''),
                        '两院院士/其他院士/Fellow': ''
                    })
        # 结构补查扩展作者
        known = {(s['Name'], s['Institution'], s['Title']) for s in scholar_df}
        for profile in extra_profiles or []:
            if profile.get("verification_status") != "verified" or not profile.get("name"):
                continue
            honors = [h for h in profile.get("honors") or [] if h.get("status") == "verified"]
            if not honors:
                continue
            titles = " / ".join(h["title"] + (f" ({h['year']})" if h.get("year") else "") for h in honors)
            institution = profile.get("affiliation") or ""
            key = (profile["name"], institution, titles)
            if key in known:
                continue
            known.add(key)
            scholar_df.append({
                'Name': profile["name"],
                'Institution': institution,
                'Country': profile.get("country") or '',
                'Job': '',
                'Title': titles,
                'IdentityStatus': 'verified',
                'HonorSources': " / ".join(dict.fromkeys(
                    s.get("url") for h in honors for s in h.get("evidence") or [] if s.get("url"))),
                'PaperTitle': '（施引作品作者）',
                'PaperCitations': 0,
                'PaperYear': '',
                'PaperLink': '',
                'CitingPaper': profile.get("paper") or '',
                '两院院士/其他院士/Fellow': ''
            })

        scholar_df = pd.DataFrame(scholar_df)
        if scholar_df.empty:
            scholar_df = pd.DataFrame(columns=['Name','Institution','Country','Job','Title','IdentityStatus','HonorSources',
                'PaperTitle','PaperCitations','PaperYear','PaperLink','CitingPaper','两院院士/其他院士/Fellow'])
            selected_df = scholar_df.copy()
        else:
            scholar_df = tag_scholar(scholar_df)
            # Top-tier: only 两院院士/其他院士/重大奖项/Fellow (not 国家级人才/知名机构核心/大学领导层)
            selected_df = scholar_df[scholar_df['两院院士/其他院士/Fellow'].isin(scholar_tiers.TOP_TIERS)].reset_index(drop=True)

        scholar_df.to_excel(renowned_scholar_excel_outputs[0], sheet_name='All Renowned scholars', index=False)
        selected_df.to_excel(renowned_scholar_excel_outputs[1], sheet_name='Top-tier scholars', index=False)

    # Backward-compatible alias for the old misspelled name
    highligh_renowned_scholar = highlight_renowned_scholar

    def export(
        self,
        input_file: Path,
        excel_output: Path,
        json_output: Path,
        extra_profiles=None
    ):
        """
        导出结果为Excel和JSON格式

        Args:
            input_file: 输入JSONL文件(来自author_searcher)
            excel_output: 输出Excel文件路径
            json_output: 输出JSON文件路径
        """
        self.log_callback("正在加载数据...")

        # 读取JSONL文件
        if not input_file.exists():
            self.log_callback(f"⚠️ 输入文件不存在: {input_file}，将生成空输出文件")
            excel_output.parent.mkdir(parents=True, exist_ok=True)
            json_output.parent.mkdir(parents=True, exist_ok=True)
            pd.DataFrame().to_excel(excel_output, index=False)
            with open(json_output, 'w', encoding='utf-8') as f:
                json.dump([], f, ensure_ascii=False)
            return

        data = []
        with open(input_file, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    data.append(json.loads(line))
                except json.JSONDecodeError:
                    self.log_callback(f"⚠️ 跳过损坏的 JSON 行: {line[:80]}")

        # 展平数据结构
        flattened = []
        for line in data:
            for _, content in line.items():
                flattened.append(content)

        self.log_callback(f"共 {len(flattened)} 条记录")

        # 确保输出目录存在
        excel_output.parent.mkdir(parents=True, exist_ok=True)
        json_output.parent.mkdir(parents=True, exist_ok=True)

        # 导出Excel
        self.log_callback("正在生成Excel文件...")
        try:
            # Full evidence and attempt traces remain in JSON. Avoid Excel's cell limit.
            df = pd.DataFrame(flattened).drop(columns=["Citation_Evidence"], errors="ignore")
            if "Citation_Descriptions" in df:
                df["Citation_Paragraph_Count"] = df["Citation_Descriptions"].map(
                    lambda v: len(v) if isinstance(v, list) else 0)
            for field in ("Citation_Descriptions", "Citation_Impact", "Formated Renowned Scholar", "Pending_Scholars"):
                if field in df:
                    df[field] = df[field].map(lambda v: json.dumps(v, ensure_ascii=False)
                                               if isinstance(v, (list, dict)) else v)
            # XML forbids control bytes from PDF math fonts. Keep JSON verbatim.
            df = df.replace(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", regex=True)
            df.to_excel(excel_output, index=False)
            self.log_callback(f"Excel文件已保存: {excel_output}")
        except Exception as e:
            self.log_callback(f"Excel导出失败: {e}")
            raise

        # ## 高亮重量级学者
        renowned_scholar_excel_output1 = excel_output.with_stem(excel_output.stem + "_all_renowned_scholar")
        renowned_scholar_excel_output1.parent.mkdir(parents=True, exist_ok=True)
        renowned_scholar_excel_output2 = excel_output.with_stem(excel_output.stem + "_top-tier_scholar")
        renowned_scholar_excel_output2.parent.mkdir(parents=True, exist_ok=True)
        renowned_scholar_excel_outputs = [renowned_scholar_excel_output1,renowned_scholar_excel_output2]
        self.log_callback("正在生成重量级学者Excel文件...")
        try:
            self.highlight_renowned_scholar(flattened, renowned_scholar_excel_outputs,
                                            extra_profiles=extra_profiles)
            self.log_callback(f"重量级学者Excel文件已保存: {renowned_scholar_excel_outputs}")
        except Exception as e:
            self.log_callback(f"重量级学者Excel导出失败: {e}")
            raise

        # 导出JSON
        self.log_callback("正在生成JSON文件...")
        try:
            with open(json_output, 'w', encoding='utf-8') as f:
                json.dump(flattened, f, ensure_ascii=False, indent=3)
            self.log_callback(f"JSON文件已保存: {json_output}")
        except Exception as e:
            self.log_callback(f"JSON导出失败: {e}")
            raise

        self.log_callback("导出完成!")
