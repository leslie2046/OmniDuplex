import { readFileSync, readdirSync, existsSync } from 'node:fs'
import { dirname, join, relative, sep } from 'node:path'
import postcss from 'postcss'
import parse from 'postcss-value-parser'
import ts from 'typescript'
import assert from 'node:assert/strict'

const archive = '../docs/design/console/ui'
const read = file => readFileSync(file,'utf8')
const tokens = new Set()
postcss.parse(read(join(archive,'tokens.css'))).walkDecls(/^--od-/, d => { tokens.add(d.prop) })
const color = /^(?:#[a-f0-9]{3,8}|rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|white|black|red|blue|green|gray|grey)$/i
const spacing = /^(?:(?:row-|column-)?gap|(?:padding|margin)(?:-.+)?|border(?:-.+)?-radius|font-size|letter-spacing)$/
function checkCss(css, file, strict=true) {
  const errors = []
  postcss.parse(css,{from:file}).walkDecls(d=>{
    const fail = what => errors.push(file+':'+d.source.start.line+' '+what+' · '+d.toString())
    if (d.prop.startsWith('--od-') || d.prop.startsWith('--ant-')) fail('主题变量必须在唯一来源定义')
    parse(d.value).walk(node=>{
      if (node.type==='function' && node.value==='url') return false
      if (node.type!=='word' && node.type!=='function') return
      if (node.value.startsWith('--od-') && !tokens.has(node.value)) fail('未知主题变量')
      if (!strict) return
      if (color.test(node.value)) fail('颜色请使用主题变量')
      if (spacing.test(d.prop) && /^-?(?:\d+\.?\d*|\.\d+)(?:px|r?em|pt|v[wh]|%)$/i.test(node.value)) fail('排版或间距请使用主题变量')
    })
  })
  return errors
}
function checkJs(code,file,shared=false) {
  const errors=[]
  const tree=ts.createSourceFile(file,code,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX)
  function visit(n) {
    const fail = msg => errors.push(file+':'+(tree.getLineAndCharacterOfPosition(n.getStart()).line+1)+' '+msg)
    if (!shared && (ts.isImportDeclaration(n)||ts.isExportDeclaration(n)) && n.moduleSpecifier &&
        /^['"](?:antd|@ant-design\/icons)(?:\/|['"])/.test(n.moduleSpecifier.getText())) fail('请通过 src/ui 使用组件')
    if (ts.isJsxAttribute(n) && n.name.getText()==='style') fail('请使用 CSS 类和主题变量')
    if (ts.isStringLiteralLike(n) && /^(#[0-9a-f]{3,8}|(?:rgba?|hsla?|oklch)\()/i.test(n.text)) fail('禁止内联颜色')
    ts.forEachChild(n,visit)
  }
  visit(tree)
  return errors
}
assert.equal(checkCss('.a{gap:8px;color:#abc;padding:0 1rem;background:rgb(1 2 3);color:var(--od-unknown)}','bad.css').length,5)
assert.equal(checkJs("import {Button} from 'antd'; const a=<div style={{color:'#fff'}}/>",'bad.tsx').length,3)
assert.deepEqual(checkCss('.a{margin:auto;gap:var(--od-gap);color:var(--od-link)}','ok.css'),[])
const errors=[]
for(const entry of readdirSync('src',{recursive:true,withFileTypes:true})){
  if(!entry.isFile()) continue
  const file=join(entry.parentPath,entry.name)
  if(file.endsWith('.css')) errors.push(...checkCss(read(file),file))
  if(/\.[jt]sx?$/.test(file)) errors.push(...checkJs(read(file),file,relative('src',file).split(sep)[0]==='ui'))
}
for(const name of readdirSync(archive)){
  if(name.endsWith('.css') && name!=='tokens.css'){
    const file=join(archive,name)
    errors.push(...checkCss(read(file),file,false))
  }
}
const skill = '../.agents/skills/omniduplex-frontend-design'
for (const file of ['../AGENTS.md', join(skill,'SKILL.md'), join(skill,'references/patterns.md')]) {
  for (const [,target] of read(file).matchAll(/\]\(([^)#]+)(?:#[^)]*)?\)/g)) {
    if (!target.includes('://') && !existsSync(join(dirname(file),target))) errors.push(file+' · 链接失效 '+target)
  }
}
if(existsSync('../.agents/skills/omniduplex-frontend-design/assets/tokens.css')) errors.push('请删除 Skill 中重复的变量副本')
if(errors.length){console.error(errors.join('\n'));process.exitCode=1}
else console.log('Design rules passed · '+tokens.size+' tokens')
