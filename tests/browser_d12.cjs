/* 浏览器验收仅连接本地隔离数据库，不启动真实模型调度。 */
const {chromium}=require('playwright');
const assert=require('node:assert/strict');

async function main(){
  const base=process.env.D12_BROWSER_APP||'http://127.0.0.1:8810';
  assert(['127.0.0.1','localhost'].includes(new URL(base).hostname));
  assert(process.env.D12_BROWSER_PASSWORD,'设置临时测试账户口令');
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||'/usr/bin/chromium',args:['--no-sandbox']});
  const errors=[];
  try{
    for(const width of [1440,390,320]){
      const page=await browser.newPage({viewport:{width,height:920}});
      page.on('pageerror',e=>errors.push(e.message));
      await page.goto(base+'/admin');
      await page.getByLabel('管理员标识').fill('AdminAA');
      await page.getByLabel('密码或登录密钥').fill(process.env.D12_BROWSER_PASSWORD);
      await page.getByRole('button',{name:'登录',exact:true}).click();
      await page.getByRole('heading',{name:'赛事创建向导'}).waitFor();
      await page.getByLabel('赛事名称').fill('D12 手动组队 '+width);
      const next=page.getByRole('button',{name:'下一步',exact:true});
      await next.click();
      await page.getByLabel('每局回合上限（可选）').fill('4');
      await next.click();
      const rows=page.locator('.d1-model input[type=checkbox]');
      assert.equal(await rows.count(),4);
      for(const box of await rows.all())await box.check();
      await next.click();
      await page.getByLabel('自定义局数、多人和混合阶段').check();
      const stages=page.locator('.d12-stage');
      await stages.nth(0).getByLabel('阶段名称').fill('100 局循环');
      await stages.nth(0).getByLabel('比赛局数',{exact:true}).fill('100');
      await page.getByRole('button',{name:'添加阶段'}).click();
      const ffa=stages.nth(1);
      await ffa.getByLabel('比赛模式').selectOption('ffa');
      await ffa.getByLabel('参赛资格').selectOption('previous');
      await ffa.getByLabel('每组固定局数').fill('7');
      await page.getByRole('button',{name:'添加阶段'}).click();
      const team=stages.nth(2);
      await team.getByLabel('比赛模式').selectOption('team');
      await team.getByRole('button',{name:'新增队伍'}).click();
      await team.getByRole('button',{name:'新增队伍'}).click();
      await team.getByLabel('队名',{exact:true}).nth(0).fill('曙光队');
      await team.getByLabel('队名',{exact:true}).nth(1).fill('远岸队');
      for(let i=1;i<=4;i++)await team.getByLabel('模拟参赛 '+i+'所在队伍').selectOption(i<=2?'0':'1');
      await team.getByLabel('比赛局数',{exact:true}).fill('3');
      await page.getByRole('button',{name:'计算规模预估'}).click();
      await page.getByText(/至多 610 局/).waitFor();
      await page.getByLabel('确认执行超过 500 局的计算任务').check();
      assert.equal(await page.locator('textarea:visible').count(),0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2),true);
      if(process.env.D12_SCREENSHOTS&&width===390){
        await team.scrollIntoViewIfNeeded();
        await page.screenshot({path:process.env.D12_SCREENSHOTS+'/D1.2-移动端组队.png'});
      }
      await next.click();
      await next.click();
      await page.getByRole('button',{name:'运行开赛预检'}).click();
      await page.getByText('服务端规则及名单校验通过。',{exact:true}).waitFor();
      await next.click();
      await page.getByRole('button',{name:'预览并保存草稿'}).click();
      await page.getByRole('alertdialog',{name:'保存赛事草稿'}).getByRole('button',{name:'确认提交'}).click();
      await page.getByRole('button',{name:'预览开始开发'}).waitFor();
      // 校验存储的数据，保持调度服务关闭。
      const season=String(new Date().getUTCFullYear());
      const events=await (await page.request.get(base+'/api/admin/events?season='+season+'&search='+encodeURIComponent('D12 手动组队 '+width))).json();
      assert.equal(events.items.length,1);
      const opts=events.items[0].options.d12;
      assert.equal(opts.stages[0].series.games,100);
      assert.equal(opts.stages[1].mode,'ffa');
      assert.deepEqual(opts.stages[2].teams.map(t=>t.members.length),[2,2]);
      console.log(width+' px 阶段编辑、自定义局数、手动组队、规模确认和草稿持久化通过');
      await page.close();
    }
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
