"""Render Podcast Carousel Copy Specs through the Design System template."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from PIL import Image

from shared.schemas.podcast_carousel import (
    CAROUSEL_CANVAS,
    CAROUSEL_TEXT_SAFE_RECTS,
    CarouselReviewManifestV1,
    CarouselReviewPage,
    CoverLayoutOverride,
    PageFitDiagnostic,
    PodcastCarouselCopySpecV1,
    TemplateSnapshot,
    receipt_for,
)

_RENDER_TEMPLATE = "PodcastCarouselRender.html"
_BUNDLE_ASSETS = (
    "assets/logo/face-mark-black.png",
    "assets/logo/podcast-cover-white-on-orange.png",
    "assets/patterns/shards-orange-on-gray.png",
)
_DEFAULT_CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
_PLAYWRIGHT_HELPER = Path(__file__).with_name("podcast_carousel_render.cjs")


def _digest_files(files: list[tuple[str, Path]]) -> str:
    digest = hashlib.sha256()
    for relative, path in sorted(files):
        digest.update(relative.replace("\\", "/").encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


def _bundle_sources(template_dir: Path) -> list[tuple[str, Path]]:
    if not (template_dir / _RENDER_TEMPLATE).is_file():
        raise FileNotFoundError(f"Design System render template missing: {_RENDER_TEMPLATE}")
    sources = [
        (path.relative_to(template_dir).as_posix(), path)
        for path in template_dir.iterdir()
        if path.is_file()
    ]
    design_root = template_dir.parents[1]
    for relative in _BUNDLE_ASSETS:
        source = design_root / relative
        if not source.is_file():
            raise FileNotFoundError(f"Design System asset missing: {source}")
        sources.append((relative, source))
    return sources


def snapshot_template(template_dir: Path, package_root: Path) -> TemplateSnapshot:
    """Create one content-addressed, immutable-at-runtime template bundle."""

    sources = _bundle_sources(template_dir)
    digest = _digest_files(sources)
    destination = package_root / "templates" / digest
    if not destination.exists():
        for relative, source in sources:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    snapshot_files = [
        (path.relative_to(destination).as_posix(), path)
        for path in destination.rglob("*")
        if path.is_file()
    ]
    if _digest_files(snapshot_files) != digest:
        raise ValueError("Template Snapshot content does not match its hash")
    return TemplateSnapshot(root=str(destination.resolve()), sha256=digest)


def _safe_script_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace(
        "</script", "<\\/script"
    )


def _data_uri(path: Path) -> str:
    suffix = path.suffix.lower()
    media_type = "image/png" if suffix == ".png" else "application/octet-stream"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{media_type};base64,{encoded}"


_COVER = CoverLayoutOverride()
# 設計系統的模板是 1080×1080；4:5 的高度與重新構圖寫在這裡，跟程式一起進版控。封面的人放大、
# 金句的對話框和人一起放大（尾巴仍指著他）、結尾的節目封面放大並往下移。
_CANVAS_STYLE = f"""<style data-carousel-canvas>
html,body,#canvas{{height:{CAROUSEL_CANVAS[1]}px}}
.cover .guest{{right:{_COVER.guest_right_px}px;bottom:{_COVER.guest_bottom_px}px;
  height:{_COVER.guest_height_px}px}}
.hook .question-mark{{font-size:800px;bottom:-130px}}
.point-body{{max-height:640px}}
.quote-a .dots{{height:520px}}
.bubble{{top:200px;height:540px}}.bubble:after{{right:345px}}
.quote-a-copy{{top:255px;height:390px}}.quote-a-text{{max-height:380px}}
.quote-a .guest{{right:-72px;bottom:-14px;height:600px}}
.quote-a .quote-by{{bottom:130px;font-size:56px}}
.host-panel{{height:340px}}.host-panel img{{height:340px}}
.guest-panel{{height:790px}}.guest-panel img{{height:390px;right:40px}}
.guest-answer{{right:34px;top:34px;bottom:380px;padding:0 30px;align-items:safe center}}
.guest-answer p{{padding:26px 0}}
:root{{--cta-logo-top:232px}}
.podcast-cover{{left:325px;width:430px;height:430px}}
.cta-copy{{top:756px}}.search{{font-size:34px}}
</style>"""
_CANVAS_STYLE_RE = re.compile(r"<style data-carousel-canvas>.*?</style>", re.DOTALL)


def _layout_override_markup(spec: PodcastCarouselCopySpecV1) -> str:
    cover = spec.layout_overrides.cover
    legacy = ""
    if cover is not None:
        legacy = (
            f":root{{--type-cover-title:{cover.title_font_size_px}px}}\n"
            ".cover .guest{"
            f"right:{cover.guest_right_px}px!important;"
            f"bottom:{cover.guest_bottom_px}px!important;"
            f"height:{cover.guest_height_px}px!important"
            "}\n"
        )
    quote = spec.layout_overrides.quote
    if quote is not None:
        # A 版的去背照直接掛在畫布上，B 版掛在 `.guest-panel` 裡；兩者都是絕對
        # 定位、同一組欄位，所以一條規則同時蓋掉。沒有 override 時完全不出手，
        # 各版型維持自己的算圖預設。
        legacy += (
            ".quote-a .guest,.quote-b .guest-panel img{"
            f"right:{quote.guest_right_px}px!important;"
            f"bottom:{quote.guest_bottom_px}px!important;"
            f"height:{quote.guest_height_px}px!important"
            "}" + chr(10)
        )
    return (
        "<style data-carousel-layout-overrides>\n"
        "[data-fit-region]{white-space:pre-wrap;height:auto}\n"
        f"{legacy}</style>"
    )


_EDITOR_PATCH_SCRIPT = r"""
  const canonicalTextSafeRects={};
  const canonicalTextLayouts=()=>spec.layout_overrides?.text_regions||[];
  let activeEditorPatch=canonicalTextLayouts();
  const applyManualLines=(region,lines)=>{
    if(!lines)return;
    const node=canvas.querySelector(`[data-fit-region="${page.role}.${region}"]`);
    if(!node)return;
    const mark=node.querySelector(".em-box,.em-orange");
    const emphasis=mark?.textContent||null,kind=mark?.className;
    let emphasisApplied=false;
    node.replaceChildren();
    lines.forEach((line,index)=>{
      if(index)node.append(el("br"));
      const at=emphasis&&!emphasisApplied?line.indexOf(emphasis):-1;
      if(at<0){node.append(document.createTextNode(line));return}
      emphasisApplied=true;
      node.append(document.createTextNode(line.slice(0,at)),el("span",kind,emphasis),document.createTextNode(line.slice(at+emphasis.length)));
    });
  };
  window.applyEditorPatch=(patch=activeEditorPatch)=>{
    activeEditorPatch=patch;
    for(const item of patch.filter(candidate=>candidate.page_id===page.page_id)){
      const node=canvas.querySelector(`[data-fit-region="${item.role}.${item.region}"]`);
      if(!node)continue;
      const value=item.values;
      node.querySelectorAll("br[data-auto-break]").forEach(line=>line.remove());
      node.style.whiteSpace="";node.style.wordBreak="";node.style.textWrap="";
      applyManualLines(item.region,value.lines);
      node.style.width=`${value.width_px}px`;
      node.style.maxWidth="none";node.style.height="auto";node.style.maxHeight="none";
      node.style.fontSize=`${value.font_start_px}px`;
      node.dataset.fitStart=String(value.font_start_px);node.dataset.fitLocked="true";
      const safe=canonicalTextSafeRects[`${item.role}.${item.region}`];
      if(safe){node.dataset.editorSafeLeft=String(safe[0]);node.dataset.editorSafeTop=String(safe[1]);node.dataset.editorSafeRight=String(safe[2]);node.dataset.editorSafeBottom=String(safe[3])}
      node.style.transform="none";
      const rect=node.getBoundingClientRect();
      node.style.transform=`translate(${value.x_px-rect.left}px,${value.y_px-rect.top}px)`;
    }
  };
"""

# 標題與金句只在詞和詞之間換行。模板原本是逐字換行，會把「下班後」「出來」拆開、最後一行
# 只剩「來？」「裡」；代理以前靠改字來避開，改了字又得再查一次出處（2026-12-22 傑克飛副本
# 多跑了兩輪）。封面、開場、重點的大字由 breakHeadline 整句一起排，封面重點框自成一行；
# 金句每行差不多長。只加換行標記，textContent 不變；修修在編輯器調過的（fitLocked）照他的
# 位置、寬度與字級，一樣不拆詞，只有他自己排過行（lines）的才完全不處理。
_WORD_WRAP_SCRIPT = r"""
  const wordWrapRegions=[
    "cover.headline","hook.question","point.headline","quote.text","cta.episode_topic"
  ];
  const closingMarks=/^[，。、；：？！」』）…]/,openingMarks=/[「『（]$/;
  // 內文最後一行不要只剩一個字（「做。」「動。」）：最後幾個詞綁在一起換行。
  // text-wrap:pretty 對中文沒有作用。
  const keepTail=(node)=>{
    const text=node.lastChild;
    if(text?.nodeType!==3||!Intl.Segmenter)return;
    const segmenter=new Intl.Segmenter("zh-Hant",{granularity:"word"});
    let tail="";
    for(const {segment} of [...segmenter.segment(text.data)].reverse()){
      if(tail.length>=5)break;
      tail=segment+tail;
    }
    if(tail.length>10||tail.length===text.data.length)return;
    const span=el("span",null,tail);
    span.style.whiteSpace="nowrap";
    text.data=text.data.slice(0,-tail.length);
    node.append(span);
  };
  // 結尾卡放的是整句節目標題，比以前長：在標點與「ft.」前面換行，最多三行；
  // 兩個標點之間太長的那一段，從中間的詞斷開。模板只留兩行的高度，這裡放寬到三行。
  const halve=(token)=>{
    const middle=token.length/2;let best=0;
    for(const {segment,index} of new Intl.Segmenter("zh-Hant",{granularity:"word"}).segment(token)){
      const before=token.slice(0,index);
      if(!index||closingMarks.test(segment)||openingMarks.test(before)||/\d\s*$/.test(before))continue;
      if(Math.abs(index-middle)<Math.abs(best-middle))best=index;
    }
    return best?[token.slice(0,best),token.slice(best)]:[token];
  };
  const breakTitle=(node)=>{
    node.style.maxHeight="244px";
    const css=getComputedStyle(node),limit=node.parentElement.clientWidth;
    const pen=document.createElement("canvas").getContext("2d");
    pen.font=`${css.fontWeight} 56px ${css.fontFamily}`;
    const wide=(text)=>pen.measureText(text.trim()).width>limit;
    const tokens=node.textContent.split(/(?<=[，。？！：；])(?![」』）？！])|(?=\s+ft\.)/i)
      .flatMap(token=>wide(token)?token.split(/(?=「)/):[token])
      .flatMap(token=>wide(token)?halve(token):[token]);
    if(tokens.some(wide))return false;
    const lines=[];
    for(const token of tokens){
      if(lines.length&&!wide(lines[lines.length-1]+token))lines[lines.length-1]+=token;
      else lines.push(token);
    }
    if(lines.length>3)return false;
    node.querySelectorAll("br").forEach(value=>value.remove());
    node.normalize();
    let offset=0;
    for(const line of lines.slice(0,-1)){
      offset+=line.length;
      const walker=document.createTreeWalker(node,NodeFilter.SHOW_TEXT);
      let seen=0,text;
      while((text=walker.nextNode())&&seen+text.data.length<offset)seen+=text.data.length;
      const rest=text.splitText(offset-seen);
      rest.before(el("br"));
    }
    node.style.width="100%";
    node.style.whiteSpace="nowrap";
    return true;
  };
  // 封面、開場、重點的大字：整句一起決定在哪裡分行、用多大的字。
  // 重點框整塊不拆，瀏覽器會把前面的字塞滿一行，剩下的擠成單獨一行（2026-12-23 修修：
  // 「一個還在上班、不敢裸辭的人，／要怎麼／[在下班後啟動自己的第二曲線]？」「這地方的排版
  // 很奇怪吧？」）。所以先挑標點，再挑詞和詞之間，一行不要只剩兩三個字，也不要停在
  // 「一個」「先」這種後面還有話的字；為了斷得好看可以把字縮小一點。
  const headlineRegions=["cover.headline","hook.question","point.headline"];
  const suffix=/^[後前時裡中內外上下的了著過們嗎呢吧啊]$/;
  const dangling=new RegExp("(?:^|[^第])(?:[一這那每兩幾][個種件張]"
    +"|[在把跟從先要會能也都被讓用選做為和與就再又很更最])$");
  const words=(text)=>{
    const parts=[];
    for(const {segment} of new Intl.Segmenter("zh-Hant",{granularity:"word"}).segment(text)){
      const last=parts[parts.length-1];
      const glued=last!==undefined&&(closingMarks.test(segment)||openingMarks.test(last)
        ||suffix.test(segment)||/^\s+$/.test(segment)||/\d\s*$/.test(last));
      if(glued)parts[parts.length-1]+=segment;
      else parts.push(segment);
    }
    return parts;
  };
  const breakHeadline=(item)=>{
    const node=item.node,mark=node.querySelector(".em-box,.em-orange");
    if(!mark||node.textContent.includes("\n"))return false;
    const text=node.textContent,at=text.indexOf(mark.textContent);
    const ownLine=item.region==="cover.headline"&&at>0;
    const before=words(text.slice(0,at)),after=words(text.slice(at+mark.textContent.length));
    let tail="";
    while(after.length&&closingMarks.test(after[0]))tail+=after.shift();
    const plain=(value)=>({text:value});
    const tokens=[...before.map(plain),{text:mark.textContent,tail,mark:true},...after.map(plain)];
    const css=getComputedStyle(node),markCss=getComputedStyle(mark);
    const limit=node.parentElement.clientWidth;
    const padding=["paddingLeft","paddingRight","borderLeftWidth","borderRightWidth"]
      .reduce((sum,name)=>sum+(parseFloat(markCss[name])||0),0);
    const tall=["paddingTop","paddingBottom","borderTopWidth","borderBottomWidth","marginTop"]
      .reduce((sum,name)=>sum+(parseFloat(markCss[name])||0),0);
    let maxHeight=(parseFloat(css.maxHeight)||Infinity)+24;
    if(item.region==="hook.question"){  // 下面的小字先佔位，大字用剩下的高度
      const box=node.parentElement,gap=parseFloat(getComputedStyle(box).rowGap)||0;
      const others=[...box.children].filter(child=>child!==node);
      maxHeight=Math.min(maxHeight,others.reduce((left,child)=>left-child.offsetHeight-gap,box.clientHeight));
    }
    const pen=document.createElement("canvas").getContext("2d");
    pen.font=`${css.fontWeight} 100px ${css.fontFamily}`;
    const widths=tokens.map(token=>pen.measureText(token.text+(token.tail||"")).width/100);
    // 一行一行往下加，每一種行數各留最好的一種排法，最後在放得下的行數裡挑
    const layout=(size,maxLines)=>{
      let previous=[{cost:0,lines:[]}],result=null;
      for(let count=1;count<=maxLines;count+=1){
       const best=[];
       for(let end=1;end<=tokens.length;end+=1){
        best[end]=null;
        let width=0;
        for(let start=end-1;start>=0;start-=1){
          width+=widths[start]*size+(tokens[start].mark?padding:0);
          if(width>limit)break;
          const line=tokens.slice(start,end),boxed=line.some(token=>token.mark);
          if(ownLine&&boxed&&!line[0].mark)continue;
          if(!previous[start])continue;
          const words=line.map(token=>token.text+(token.tail||"")).join("").trim();
          const last=end===tokens.length;
          let cost=((limit-width)/limit)**2*(last?2:6);
          if(words.replace(/[，。、；：？！\s]/g,"").length<=3&&!line[0].mark)cost+=14;
          if(!last&&!/[，。、；：？！]$/.test(words)&&!(ownLine&&tokens[end].mark))
            cost+=dangling.test(words)?8:tokens[end].mark?1:tokens[end-1].text.trim().length===1?8:3;
          const total=previous[start].cost+cost;
          if(!best[end]||total<best[end].cost)best[end]={cost:total,lines:[...previous[start].lines,[start,end]]};
        }
       }
       const whole=best[tokens.length];
       if(whole&&(!result||whole.cost<result.cost))result=whole;
       previous=best;
      }
      return result;
    };
    item.fullSize??=item.start;
    let chosen=null;
    for(let size=item.fullSize;size>=item.absoluteMin;size-=2){
      const flat=ownLine?tall:0;
      const result=layout(size,Math.floor((maxHeight-flat)/(size*item.lineHeight)));
      if(!result)continue;
      const cost=result.cost+(item.fullSize-size)/item.fullSize*30+(size<item.minReadable?15:0);
      if(!chosen||cost<chosen.cost)chosen={cost,size,lines:result.lines};
    }
    if(!chosen)return false;
    node.replaceChildren();
    chosen.lines.forEach(([start,end],index)=>{
      if(index){const line=el("br");line.dataset.autoBreak="1";node.append(line)}
      for(const token of tokens.slice(start,end))
        token.mark?node.append(mark,document.createTextNode(token.tail)):node.append(document.createTextNode(token.text));
    });
    node.normalize();
    node.style.whiteSpace="nowrap";
    item.start=chosen.size;
    return true;
  };
  // 內文換行就是分段（修修 2026-12-24：「沒有分段，真的有一點難閱讀，尤其是在手機上面，
  // 文字全部擠在一起，看起來壓力很大」）。他打一次或兩次換行都一樣，每一張卡的間距也一樣：
  // 「段落跟段落中間的間隔要比句跟句中間的間隔大，但是也不要大太多」。
  const paragraphs=(text)=>text.split(/\n+/).map(part=>part.trim()).filter(Boolean);
  const asParagraph=(block,index)=>{
    block.style.display="block";block.style.lineHeight="1.5";
    if(index)block.style.marginTop=".5em";
    return block;
  };
  const splitBody=()=>{
    const node=canvas.querySelector('[data-fit-region="point.body"]');
    if(!node||node.childElementCount)return;
    const parts=paragraphs(node.textContent);
    node.style.maxHeight="";
    if(parts.length<2)return;
    node.replaceChildren(...parts.map((part,index)=>asParagraph(el("span",null,part),index)));
  };
  // 開場的內文兩句以上時，最後一句是給讀者的承諾，自成一段；只在詞和詞之間換行，
  // 「5 個心法」不拆，最後一行不要只剩一兩個字。修修自己排過行的（lines）照他的。
  const splitPromise=()=>{
    const node=canvas.querySelector('[data-fit-region="hook.bridge"]');
    if(!node||!Intl.Segmenter)return;
    // 大字先排，用的是這一塊還沒調過字級的高度；審核頁預覽會重排很多次，每次都從頭來
    if(node.dataset.fitLocked!=="true")node.style.fontSize=node.style.lineHeight=node.style.maxHeight="";
    if(node.childElementCount)return;
    const text=node.textContent.trim(),typed=paragraphs(text);
    const at=text.search(/[^。！？]+[。！？]+[」』]?$/);
    if(node.dataset.fitLocked!=="true")delete node.dataset.fitStart;
    if(typed.length<2&&at<1)return;
    node.replaceChildren();
    // 模板的 34px 在手機上只剩 12px，分段之後有空間就用重點卡的大小
    node.dataset.fitStart="42";
    (typed.length>1?typed:[text.slice(0,at),text.slice(at)]).forEach((part,index)=>{
      const line=asParagraph(el("span"),index);
      line.style.wordBreak="keep-all";
      const pieces=[];
      for(const word of words(part)){
        if(/\d\s*[個種件張]$/.test(pieces[pieces.length-1]||""))pieces[pieces.length-1]+=word;
        else pieces.push(word);
      }
      while(pieces.length>2&&pieces[pieces.length-1].length<5)
        pieces.push(pieces.splice(-2).join(""));
      pieces.forEach((piece,order)=>{
        if(order)line.append(el("wbr"));
        const keep=el("span",null,piece);keep.style.whiteSpace=/\S\s+\S/.test(piece)?"nowrap":"";
        line.append(keep);
      });
      node.append(line);
    });
  };
  // 定稿貼文請讀者留言關鍵字時，最後一張跟著說同一件事
  const askForComment=()=>{
    const line=canvas.querySelector(".search");
    if(line&&page.comment_keyword)line.textContent=`留言「${page.comment_keyword}」，我把節目連結傳給你`;
  };
  // 他拉過的文字要停在他放的位置：行高、斷行、旁邊文字的字級都會讓置中的區塊移動，
  // 排完再對齊一次（2026-12-24 傑克飛第 8 張高了 5px）
  const placeEdited=()=>{
    for(const item of activeEditorPatch.filter(entry=>entry.page_id===page.page_id)){
      const node=canvas.querySelector(`[data-fit-region="${item.role}.${item.region}"]`);
      if(node?.dataset.fitLocked!=="true")continue;
      node.style.transform="none";
      const rect=node.getBoundingClientRect();
      node.style.transform=
        `translate(${item.values.x_px-rect.left}px,${item.values.y_px-rect.top}px)`;
    }
  };
  const wrapByWord=(item)=>{
    const locked=item.node.dataset.fitLocked==="true";
    if(locked)item.node.style.lineHeight=String(item.lineHeight);
    wrapWords(item,locked);
    if(locked)placeEdited();
  };
  const wrapWords=(item,locked)=>{
    const node=item.node;
    if(locked&&(node.querySelector("br")||!wordWrapRegions.includes(item.region)))return;
    if(["point.body","hook.bridge"].includes(item.region)&&node.childElementCount){
      // 分了段就用掉大字底下剩的高度，字才不會為了分段變小；大字先排，這時高度已經定了
      const box=node.parentElement,gap=parseFloat(getComputedStyle(box).rowGap)||0;
      const others=[...box.children].filter(child=>child!==node);
      const used=others.reduce((sum,child)=>sum+child.offsetHeight+gap,0);
      // 重點卡右下角留 28px 給箭頭；開場整塊往上提了一點，上下都要留
      const lift=new DOMMatrix(getComputedStyle(box).transform).m42;
      const spare=item.region==="point.body"?28:2*Math.abs(lift);
      node.style.maxHeight=`${box.clientHeight-used-spare}px`;
      if(item.region==="point.body")[...node.children].forEach(keepTail);
      return;
    }
    if(item.region==="point.body"||item.region==="hook.bridge"){keepTail(node);return}
    if(!locked&&headlineRegions.includes(item.region)&&Intl.Segmenter&&breakHeadline(item))return;
    if(!wordWrapRegions.includes(item.region)||!Intl.Segmenter)return;
    node.style.wordBreak="keep-all";
    if(item.region!=="cover.headline")node.style.textWrap="balance";
    if(node.querySelector("wbr"))return;
    if(item.region==="cta.episode_topic"&&breakTitle(node))return;
    const segmenter=new Intl.Segmenter("zh-Hant",{granularity:"word"});
    const walker=document.createTreeWalker(node,NodeFilter.SHOW_TEXT),texts=[];
    while(walker.nextNode())texts.push(walker.currentNode);
    for(const text of texts){
      const parts=[];
      let singles=0;  // 連著的單字（「實打實」）會被切成三段，綁回一起
      for(const {segment} of segmenter.segment(text.data)){
        const last=parts[parts.length-1];
        singles=/^\p{Script=Han}$/u.test(segment)?singles+1:0;
        const glued=last!==undefined&&(closingMarks.test(segment)||openingMarks.test(last)
          ||/^\s+$/.test(segment)||/\d\s*$/.test(last)||(singles>1&&singles<=3));
        if(glued)parts[parts.length-1]+=segment;
        else parts.push(segment);
      }
      const pieces=document.createDocumentFragment();
      parts.forEach((part,index)=>{
        if(index)pieces.append(el("wbr"));
        if(!/\d\s+\S/.test(part)){pieces.append(document.createTextNode(part));return}
        const keep=el("span",null,part);
        keep.style.whiteSpace="nowrap";
        pieces.append(keep);
      });
      text.replaceWith(pieces);
    }
    const box=node.querySelector(".em-box"),after=box?.nextSibling;
    if(after?.nodeType===3&&closingMarks.test(after.data)){
      const keep=el("span");keep.style.whiteSpace="nowrap";
      box.replaceWith(keep);keep.append(box,document.createTextNode(after.data[0]));
      after.data=after.data.slice(1);
    }
  };
"""

# 金句 A 版的對話框是橢圓，模板只檢查字的外框有沒有超出高度，第一行和最後一行的頭尾
# 會壓到框線（2026-12-22 傑克飛副本：「我」字壓在邊上）。逐行檢查四角都在框內，
# 放不下就先縮行寬、再縮字級。修修在編輯器調過位置的（fitLocked）不動。
_BUBBLE_FIT_SCRIPT = r"""
  const fitBubble=(item,startSize)=>{
    const bubble=canvas.querySelector(".bubble");
    if(!bubble||item.region!=="quote.text")return startSize;
    const node=item.node,gap=22,box=bubble.getBoundingClientRect();
    const left=box.left+gap,right=box.right-gap,top=box.top+gap,bottom=box.bottom-gap;
    const rx=(right-left)*.48,ryTop=(bottom-top)*.48,ryBottom=(bottom-top)*.44;
    const inside=(x,y)=>{
      if(x<left||x>right||y<top||y>bottom)return false;
      const dx=Math.max(left+rx-x,x-(right-rx),0)/rx;
      const dy=y<top+ryTop?(top+ryTop-y)/ryTop:y>bottom-ryBottom?(y-(bottom-ryBottom))/ryBottom:0;
      return dx*dx+dy*dy<=1;
    };
    const fits=(size)=>{
      if(node.scrollHeight>node.clientHeight+2)return false;
      const range=document.createRange();range.selectNodeContents(node);
      return [...range.getClientRects()].every(rect=>{
        const middle=(rect.top+rect.bottom)/2,half=size*.5;
        return [rect.left,rect.right].every(x=>inside(x,middle-half)&&inside(x,middle+half));
      });
    };
    for(let size=startSize;size>=item.absoluteMin;size-=2){
      node.style.fontSize=`${size}px`;
      for(let width=830;width>=560;width-=30){
        node.style.maxWidth=`${width}px`;
        if(fits(size))return size;
      }
    }
    node.style.maxWidth="";node.style.fontSize=`${startSize}px`;
    return startSize;
  };
"""

_EDITOR_PROTECTED_SCRIPT = r"""
    const editorRegionNode=(region)=>
      fitTargets.find(item=>item.region===region)?.node;
    const editorProtectedCollisions=[];
    const editorContainments=[];
    if(page.role==="cover"){
      editorProtectedCollisions.push(
        ["cover.headline",".header",0],
        ["cover.headline",".guest-label",12]
      );
    }
    if(page.role==="hook"){
      editorProtectedCollisions.push(
        ["hook.question",".header",0],
        ["hook.bridge",".arrow",12]
      );
    }
    if(page.role==="point"){
      editorProtectedCollisions.push(
        ["point.headline",".header",0],
        ["point.body",".arrow",12]
      );
    }
    if(page.role==="quote"&&page.variant==="A"){
      editorProtectedCollisions.push(
        ["quote.text",".header",0],
        ["quote.text",".quote-a .guest",12]
      );
      editorContainments.push(["quote.text",".bubble",0]);
    }
    if(page.role==="quote"&&page.variant==="B"){
      editorProtectedCollisions.push(["quote.host_question",".header",0]);
    }
    if(page.role==="cta"){
      editorProtectedCollisions.push(
        ["cta.episode_topic",".header",0],
        ["cta.episode_topic",".podcast-cover",12],
        ["cta.episode_topic",".search",12],
        ["cta.episode_topic",".platforms",12]
      );
      editorContainments.push(["cta.episode_topic",".cta-copy",0]);
    }
    for(const [region,selector,gap] of editorProtectedCollisions){
      const textNode=editorRegionNode(region);
      const protectedNode=canvas.querySelector(selector);
      if(textNode&&protectedNode&&overlap(
        textNode.getBoundingClientRect(),
        protectedNode.getBoundingClientRect(),
        gap
      )){
        diagnostics.status="needs_review";
        diagnostics.notes.push(
          `editor text/protected collision: ${region} / ${selector}`
        );
      }
    }
    for(const [region,selector,inset] of editorContainments){
      const textNode=editorRegionNode(region);
      const protectedNode=canvas.querySelector(selector);
      if(!textNode||!protectedNode)continue;
      const inner=textNode.getBoundingClientRect();
      const outer=protectedNode.getBoundingClientRect();
      const contained=
        inner.left>=outer.left+inset&&inner.top>=outer.top+inset&&
        inner.right<=outer.right-inset&&inner.bottom<=outer.bottom-inset;
      if(!contained){
        diagnostics.status="needs_review";
        diagnostics.notes.push(
          `editor text containment failure: ${region} / ${selector}`
        );
      }
    }
"""

_LAYOUT_PROLOGUE = "splitBody();splitPromise();askForComment();"
_CHECKS_START = "const overlap=(a,b,gap=0)=>"
_LAYOUT_BLOCK_RE = re.compile(
    r"\n  const wordWrapRegions=\[.*?\n  const fit=window\.__carouselRefit=\(\)=>\{"
    r"[^{}]*?window\.applyEditorPatch\?\.\(\);",
    re.DOTALL,
)
#: 文字能放的範圍只寫在 schema 一處，出圖與預覽時帶進來
_SAFE_RECTS_RE = re.compile(r"const canonicalTextSafeRects=\{.*?\};", re.DOTALL)
_SAFE_RECTS = "const canonicalTextSafeRects={};".format(
    json.dumps(
        {f"{role}.{region}": rect for (role, region), rect in CAROUSEL_TEXT_SAFE_RECTS.items()}
    )
)
#: 模板的檢查寫死了 1080 的高度；置中的內容在 4:5 會往下移高度差的一半
_CANVAS_CHECKS = {
    "1080-contentBottom": f"{CAROUSEL_CANVAS[1]}-contentBottom",
    "hookContentTop>464": "hookContentTop>600",
    "below the y=464 balance": "below the y=600 balance",
    "contentTop>380": "contentTop>516",
    "below the y=380 balance": "below the y=516 balance",
}


def _with_canvas(rendered: str) -> str:
    """把 1080×1080 的模板換成現在的尺寸與構圖；換過的不會換第二次。"""

    for old, new in _CANVAS_CHECKS.items():
        rendered = rendered.replace(old, new, 1)
    rendered = _SAFE_RECTS_RE.sub(lambda _: _SAFE_RECTS, rendered, count=1)
    rendered = _CANVAS_STYLE_RE.sub("", rendered)
    # 放在修修調過的位置前面，他調的才蓋得過
    marker = "<style data-carousel-layout-overrides>"
    marker = marker if marker in rendered else "</head>"
    return rendered.replace(marker, _CANVAS_STYLE + marker, 1)


def _with_edited_places(rendered: str) -> str:
    """全部排完、開始檢查之前，把他拉過的文字放回他選的位置；加過的不會加第二次。"""

    placed = f"placeEdited();{_CHECKS_START}"
    return rendered if placed in rendered else rendered.replace(_CHECKS_START, placed, 1)


def with_current_layout(render_input: str) -> str:
    """審核頁的預覽換成現在的尺寸與排版程式，跟送出之後出的圖一樣。

    每一版圖卡存著它當時的模板與排版程式；改過之後，舊版本的預覽會跟新出的圖不一樣
    （2026-12-24 傑克飛：預覽第 2 頁空一整行、第 3 頁完全不留空，出圖兩頁都不是那樣）。
    還沒有這段排版程式的更舊版本只換尺寸。
    """

    current = (
        f"{_WORD_WRAP_SCRIPT}{_BUBBLE_FIT_SCRIPT}\n  const fit=window.__carouselRefit=()=>{{"
        f"{_LAYOUT_PROLOGUE}window.applyEditorPatch?.();"
    )
    rendered, replaced = _LAYOUT_BLOCK_RE.subn(lambda _: current, render_input, count=1)
    return _with_canvas(_with_edited_places(rendered) if replaced else rendered)


def _write_render_input(
    *,
    snapshot: TemplateSnapshot,
    spec: PodcastCarouselCopySpecV1,
    cutouts_dir: Path,
    destination: Path,
) -> None:
    template_root = Path(snapshot.root)
    source = (template_root / _RENDER_TEMPLATE).read_text(encoding="utf-8")
    if source.count("/*__CAROUSEL_SPEC__*/null") != 1:
        raise ValueError("render template must contain one spec injection marker")
    if source.count("/*__CAROUSEL_ASSETS__*/null") != 1:
        raise ValueError("render template must contain one asset injection marker")
    if source.count("<!--__BASE_HREF__-->") != 1:
        raise ValueError("render template must contain one base-href marker")
    # **排序過**的去背照清單。原本是 set，而 set 對字串的迭代順序在不同行程之間
    # 會變（PYTHONHASHSEED 隨機化）——同一份 Copy Spec 因此會產出 byte 不同的
    # render input，讓修正單完成時的「決定性重建」比對隨機失敗。
    # 2026-09-02 實測：r003 的重建在第 983,592 個 byte 起分歧，只因為內嵌素材
    # map 的鍵順序不同（`guest_thumb_v10_serious` vs `guest_v5_explaining`）。
    cutout_names = sorted(
        {
            value
            for page in spec.pages
            for value in (
                getattr(page, "cutout", None),
                getattr(page, "guest_cutout", None),
                getattr(page, "host_cutout", None),
            )
            if value
        }
    )
    assets: dict[str, str] = {
        relative: _data_uri(template_root / relative) for relative in _BUNDLE_ASSETS
    }
    for name in cutout_names:
        path = cutouts_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"Carousel cutout missing: {path}")
        assets[name] = _data_uri(path)
    rendered = source.replace(
        "<!--__BASE_HREF__-->",
        f'<base href="{template_root.resolve().as_uri()}/">',
    )
    rendered = rendered.replace(
        "/*__CAROUSEL_SPEC__*/null",
        _safe_script_json(spec.model_dump(mode="json")),
    ).replace("/*__CAROUSEL_ASSETS__*/null", _safe_script_json(assets))
    canonical_editor = "const fitTargets=[]" in rendered
    refit_markers = {
        "const fit=()=>{": (
            f"{_EDITOR_PATCH_SCRIPT}{_WORD_WRAP_SCRIPT}{_BUBBLE_FIT_SCRIPT}\n  const fit=()=>{{"
            if canonical_editor
            else "const fit=()=>{"
        ),
        "let size=item.start;": (
            "let size=item.node.dataset.fitStart?Number(item.node.dataset.fitStart):item.start;"
        ),
        'document.body.dataset.ready="1";': ('document.body.dataset.ready="1";return diagnostics;'),
    }
    for marker, replacement in refit_markers.items():
        if rendered.count(marker) != 1:
            raise ValueError(f"render template must contain one canonical refit marker: {marker}")
        rendered = rendered.replace(marker, replacement, 1)
    rendered = rendered.replace(
        "const fit=()=>{",
        "const fit=window.__carouselRefit=()=>{window.applyEditorPatch?.();",
        1,
    )
    if canonical_editor:
        rendered = rendered.replace(
            "{window.applyEditorPatch?.();",
            f"{{{_LAYOUT_PROLOGUE}window.applyEditorPatch?.();",
            1,
        )
        rendered = rendered.replace(
            "let size=item.node.dataset.fitStart",
            "wrapByWord(item);let size=item.node.dataset.fitStart",
            1,
        )
        rendered = rendered.replace(
            "while(size>item.absoluteMin&&",
            'while(item.node.dataset.fitLocked!=="true"&&size>item.absoluteMin&&',
            1,
        )
        rendered = rendered.replace(
            "diagnostics.regions[item.region]=size;if(size<item.minReadable)",
            'if(item.node.dataset.fitLocked!=="true")size=fitBubble(item,size);'
            "diagnostics.regions[item.region]=size;"
            "const editorRect=item.node.getBoundingClientRect(),"
            "editorSafeLeft=Number(item.node.dataset.editorSafeLeft),"
            "editorSafeTop=Number(item.node.dataset.editorSafeTop),"
            "editorSafeRight=Number(item.node.dataset.editorSafeRight),"
            "editorSafeBottom=Number(item.node.dataset.editorSafeBottom);"
            'const editorLocked=item.node.dataset.fitLocked==="true";'
            "if(editorLocked){"
            "diagnostics.regions[`${item.region}.editor_scroll_overflow_x`]="
            "item.node.scrollWidth-item.node.clientWidth;"
            "diagnostics.regions[`${item.region}.editor_scroll_overflow_y`]="
            "item.node.scrollHeight-item.node.clientHeight;"
            "diagnostics.regions[`${item.region}.editor_left_overflow`]="
            "editorSafeLeft-editorRect.left;"
            "diagnostics.regions[`${item.region}.editor_top_overflow`]="
            "editorSafeTop-editorRect.top;"
            "diagnostics.regions[`${item.region}.editor_right_overflow`]="
            "editorRect.right-editorSafeRight;"
            "diagnostics.regions[`${item.region}.editor_bottom_overflow`]="
            "editorRect.bottom-editorSafeBottom;}"
            "const editorOverflow=editorLocked&&("
            "item.node.scrollWidth>item.node.clientWidth+overflowTolerance||"
            "item.node.scrollHeight>item.node.clientHeight+overflowTolerance||"
            "editorRect.left<editorSafeLeft-overflowTolerance||"
            "editorRect.top<editorSafeTop-overflowTolerance||"
            "editorRect.right>editorSafeRight+overflowTolerance||"
            "editorRect.bottom>editorSafeBottom+overflowTolerance);"
            'if(editorOverflow){diagnostics.status="needs_review";'
            "diagnostics.notes.push(`${item.region} exceeds its editor safe region`)}"
            "if(size<item.minReadable)",
            1,
        )
        rendered = rendered.replace(
            "const richCover=(node,text,emphasis)=>{",
            'const richCover=(node,text,emphasis)=>{if(text.includes("\\n"))'
            'return rich(node,text,emphasis,"orange");',
            1,
        )
        rendered = rendered.replace(
            'const breakAt=text.indexOf("，");',
            'const breakAt=text.includes("\\n")?-1:text.indexOf("，");',
            1,
        )
        overlap_marker = (
            "const overlap=(a,b,gap=0)=>a.right+gap>b.left&&a.left<b.right+gap&&"
            "a.bottom+gap>b.top&&a.top<b.bottom+gap;"
        )
        if rendered.count(overlap_marker) != 1:
            raise ValueError("render template must contain one canonical overlap marker")
        rendered = rendered.replace(
            overlap_marker,
            overlap_marker
            + _EDITOR_PROTECTED_SCRIPT
            + "for(let first=0;first<fitTargets.length;first++){"
            + "for(let second=first+1;second<fitTargets.length;second++){"
            + "const a=fitTargets[first],b=fitTargets[second];"
            + "if(overlap(a.node.getBoundingClientRect(),b.node.getBoundingClientRect(),12)){"
            + 'diagnostics.status="needs_review";'
            + "diagnostics.notes.push(`editor text regions overlap: ${a.region} / ${b.region}`)"
            + "}}}",
            1,
        )
        rendered = _with_edited_places(rendered)
    if "</head>" not in rendered:
        raise ValueError("render template must contain a closing head tag")
    rendered = rendered.replace("</head>", f"{_layout_override_markup(spec)}</head>", 1)
    rendered = _with_canvas(rendered)
    destination.write_text(rendered, encoding="utf-8", newline="\n")


def _playwright_environment() -> tuple[Path, dict[str, str]]:
    node_value = os.environ.get("NAKAMA_NODE") or shutil.which("node")
    if not node_value:
        raise FileNotFoundError("Node.js is required for Podcast Carousel rendering")
    node = Path(node_value)
    env = os.environ.copy()
    configured_modules = os.environ.get("NAKAMA_NODE_PATH") or env.get("NODE_PATH")
    codex_modules = (
        Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules"
    )
    if configured_modules:
        env["NODE_PATH"] = configured_modules
    elif codex_modules.is_dir():
        env["NODE_PATH"] = str(codex_modules)
        bundled_node = codex_modules.parent / "bin" / "node.exe"
        if bundled_node.is_file():
            node = bundled_node
    return node, env


def _render_page(*, chrome: Path, url: str, screenshot: Path) -> PageFitDiagnostic:
    if not _PLAYWRIGHT_HELPER.is_file():
        raise FileNotFoundError(f"Playwright render helper missing: {_PLAYWRIGHT_HELPER}")
    node, env = _playwright_environment()
    completed = subprocess.run(
        [
            str(node),
            str(_PLAYWRIGHT_HELPER),
            str(chrome),
            url,
            str(screenshot),
            *map(str, CAROUSEL_CANVAS),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"Playwright render failed: {completed.stderr[-1200:]}")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise ValueError("Playwright render helper emitted invalid diagnostics") from error
    return PageFitDiagnostic.model_validate(payload)


def _content_sha(
    spec: PodcastCarouselCopySpecV1,
    page_index: int,
    template_sha: str,
    cutouts_dir: Path,
) -> str:
    page = spec.pages[page_index]
    point_number = sum(value.role == "point" for value in spec.pages[: page_index + 1])
    payload = {
        "template_sha256": template_sha,
        "canvas": CAROUSEL_CANVAS,
        "episode": spec.episode.model_dump(mode="json"),
        "page": page.model_dump(mode="json"),
        "page_number": page_index + 1,
        "page_total": len(spec.pages),
        "point_number": point_number,
        "layout_override": (
            spec.layout_overrides.cover.model_dump(mode="json")
            if page.role == "cover" and spec.layout_overrides.cover is not None
            else None
        ),
        "quote_layout_override": (
            spec.layout_overrides.quote.model_dump(mode="json")
            if page.role == "quote" and spec.layout_overrides.quote is not None
            else None
        ),
        "text_layout_overrides": [
            item.model_dump(mode="json")
            for item in spec.layout_overrides.text_regions
            if item.page_id == page.page_id
        ],
        "cutout_sha256": {
            name: receipt_for(cutouts_dir / name).sha256
            for name in (
                getattr(page, "cutout", None),
                getattr(page, "guest_cutout", None),
                getattr(page, "host_cutout", None),
            )
            if name
        },
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _load_render_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"pages": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"pages": {}}
    if isinstance(payload, dict) and isinstance(payload.get("pages"), dict):
        return payload
    return {"pages": {}}


def render_carousel(
    *,
    spec: PodcastCarouselCopySpecV1,
    package_root: Path,
    template_dir: Path,
    cutouts_dir: Path,
    chrome: Path = _DEFAULT_CHROME,
) -> CarouselReviewManifestV1:
    """Render or safely reuse every page in one carousel revision."""

    if not chrome.is_file():
        raise FileNotFoundError(f"Chrome executable not found: {chrome}")
    snapshot = snapshot_template(template_dir, package_root)
    revision_dir = package_root / "revisions" / spec.revision
    pages_dir = revision_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    copy_path = revision_dir / "copy_spec.v1.json"
    copy_path.write_text(spec.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    render_input = revision_dir / "render_input.html"
    _write_render_input(
        snapshot=snapshot,
        spec=spec,
        cutouts_dir=cutouts_dir,
        destination=render_input,
    )

    state_path = revision_dir / "render_state.json"
    previous = _load_render_state(state_path).get("pages", {})
    next_state: dict[str, Any] = {"pages": {}}
    review_pages: list[CarouselReviewPage] = []
    for index, page in enumerate(spec.pages):
        content_sha = _content_sha(spec, index, snapshot.sha256, cutouts_dir)
        image_path = pages_dir / f"{index + 1:02d}.png"
        prior = previous.get(page.page_id, {})
        reusable = (
            prior.get("content_sha256") == content_sha
            and image_path.is_file()
            and prior.get("image_sha256") == receipt_for(image_path).sha256
            and isinstance(prior.get("fit"), dict)
        )
        if reusable:
            fit = PageFitDiagnostic.model_validate(prior["fit"])
        else:
            url = f"{render_input.resolve().as_uri()}?{urlencode({'page': index})}"
            fit = _render_page(
                chrome=chrome,
                url=url,
                screenshot=image_path.resolve(),
            )
            with Image.open(image_path) as image:
                if image.size != CAROUSEL_CANVAS:
                    raise ValueError(f"rendered page has wrong dimensions: {image.size}")
        image_receipt = receipt_for(image_path)
        next_state["pages"][page.page_id] = {
            "content_sha256": content_sha,
            "image_sha256": image_receipt.sha256,
            "fit": fit.model_dump(mode="json"),
        }
        review_pages.append(
            CarouselReviewPage(
                page_id=page.page_id,
                page_number=index + 1,
                role=page.role,
                content_sha256=content_sha,
                image=image_receipt,
                fit=fit,
                copy_page=page,
            )
        )
    state_path.write_text(
        json.dumps(next_state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    manifest = CarouselReviewManifestV1(
        episode_id=spec.episode_id,
        revision=spec.revision,
        copy_spec=receipt_for(copy_path),
        render_input=receipt_for(render_input),
        template=snapshot,
        publish_compatibility=spec.publish_compatibility,
        pages=review_pages,
    )
    manifest_path = revision_dir / "review_manifest.v1.json"
    manifest_path.write_text(
        manifest.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (package_root / "current.json").write_text(
        json.dumps(
            {
                "episode_id": spec.episode_id,
                "revision": spec.revision,
                "manifest": str(manifest_path.resolve()),
                "manifest_sha256": receipt_for(manifest_path).sha256,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest
