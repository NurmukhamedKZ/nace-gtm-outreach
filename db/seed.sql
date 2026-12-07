-- Фейковые данные только для разработки web/ (T2). Логины вымышленные. Не использовать в проде.
-- sqlite3 local.db < db/schema.sql && sqlite3 local.db < db/seed.sql

INSERT INTO repos VALUES
 ('demo-org/llm-gateway','Internal LLM gateway',412,1,0,0,'2026-12-06T10:00:00Z'),
 ('demo-user-2/invoice-bot','Parse invoices with LLMs',3,0,0,0,'2026-12-05T08:00:00Z'),
 ('demo-user-3/shop-agent','Browser agent for e-commerce',58,0,0,0,'2026-12-01T12:00:00Z'),
 ('demo-org/analytics-db','Columnar DB',9000,1,0,0,'2026-12-06T09:00:00Z');

INSERT INTO people VALUES
 ('demo-user-1','Demo One','demo1@example.com','profile','Example Corp',NULL,NULL,120,'2026-12-07T00:00:00Z'),
 ('demo-user-2','Demo Two','demo2@example.org','commit','example.org',NULL,NULL,8,'2026-12-07T00:00:00Z'),
 ('demo-user-3','Demo Three',NULL,NULL,NULL,'https://example.net',NULL,40,'2026-12-07T00:00:00Z'),
 ('demo-user-4','Demo Four','demo4@example.com','profile',NULL,NULL,NULL,15,'2026-12-07T00:00:00Z');

INSERT INTO signals (repo,login,product,strength,kind,ref,url,snippet,updated_at) VALUES
 ('demo-org/llm-gateway','demo-user-1','router','S','dependency','requirements.txt','https://github.com/demo-org/llm-gateway/blob/main/requirements.txt#L4','litellm==1.80.0','2026-12-06T10:00:00Z'),
 ('demo-org/llm-gateway','demo-user-1','router','M','code','gateway/route.py:42','https://github.com/demo-org/llm-gateway/blob/main/gateway/route.py#L42','resp = completion(model="gpt-5", messages=msgs)  # no fallback','2026-12-06T10:00:00Z'),
 ('demo-user-2/invoice-bot','demo-user-2','docs','S','dependency','pyproject.toml','https://github.com/demo-user-2/invoice-bot/blob/main/pyproject.toml#L12','llama-parse = "^0.6"','2026-12-05T08:00:00Z'),
 ('demo-user-2/invoice-bot','demo-user-2','drex','M','code','bot/classify.py:18','https://github.com/demo-user-2/invoice-bot/blob/main/bot/classify.py#L18','"Respond with only one of: invoice, receipt, other"','2026-12-05T08:00:00Z'),
 ('demo-user-3/shop-agent','demo-user-3','browser','S','dependency','requirements.txt','https://github.com/demo-user-3/shop-agent/blob/main/requirements.txt#L2','browser-use==0.9','2026-12-01T12:00:00Z'),
 ('demo-org/analytics-db','demo-user-4','drex','W','issue','#5123','https://github.com/demo-org/analytics-db/issues/5123','Add LLM-based query suggestions?','2026-12-06T09:00:00Z');

INSERT INTO leads (id,token,login,repo,product,alt_products,channel,score,score_breakdown,drex_fit,drex_raw,status,cost_usd,latency_ms,created_at,updated_at) VALUES
 (1,'tk_demo_a1','demo-user-1','demo-org/llm-gateway','router','["drex"]','email',0.82,'{"signal_sum":1.6,"drex_fit":0.78,"freshness":1.0,"reach":0.66}',0.78,'{"source":"drex","answers":{"product":{"choice":"router","confidence":0.84,"probabilities":{"router":0.84,"drex":0.09,"none":0.03}},"worth_contacting":{"noul":0.93,"confidence":0.93}},"usage":{"input_tokens":1840,"output_tokens":0}}','drafted',0.0031,7400,'2026-12-07T06:00:00Z','2026-12-07T06:00:00Z'),
 (2,'tk_demo_b2','demo-user-2','demo-user-2/invoice-bot','docs','["drex"]','email',0.55,'{"signal_sum":1.6,"drex_fit":0.71,"freshness":1.0,"reach":0.48}',0.71,'{"source":"drex","answers":{"product":{"choice":"docs","confidence":0.76,"probabilities":{"docs":0.76,"drex":0.18,"none":0.02}},"worth_contacting":{"noul":0.93,"confidence":0.93}},"usage":{"input_tokens":1620,"output_tokens":0}}','drafted',0.0029,6900,'2026-12-07T06:00:00Z','2026-12-07T06:00:00Z'),
 (3,'tk_demo_c3','demo-user-3','demo-user-3/shop-agent','browser','[]','github',0.41,'{"signal_sum":1.0,"drex_fit":0.66,"freshness":0.8,"reach":0.78}',0.66,'{"source":"haiku-fallback","answers":{"product":{"choice":"browser","confidence":0.88,"probabilities":{"browser":0.88,"none":0.05}},"worth_contacting":{"noul":0.75,"confidence":0.75}},"usage":{"input_tokens":1300,"output_tokens":40}}','approved',0.0027,6100,'2026-12-07T06:00:00Z','2026-12-07T07:00:00Z'),
 (4,'tk_demo_d4','demo-user-4','demo-org/analytics-db','none','[]',NULL,0.04,'{"signal_sum":0.3,"drex_fit":0.12,"freshness":1.0,"reach":1.0}',0.12,'{"source":"drex","answers":{"product":{"choice":"none","confidence":0.61,"probabilities":{"none":0.61,"drex":0.22}},"worth_contacting":{"noul":0.2,"confidence":0.8}},"usage":{"input_tokens":700,"output_tokens":0}}','skipped',0.0004,900,'2026-12-07T06:00:00Z','2026-12-07T06:00:00Z');

INSERT INTO drafts (lead_id,channel,template_id,subject,body,target_url,evidence,claims,model,cost_usd,latency_ms,created_at) VALUES
 (1,'email',1,'gateway/route.py: one model, no fallback',
'Hi Demo,

Saw gateway/route.py#L42 in llm-gateway: every request goes to gpt-5 with no fallback. Drex Router picks the model per request in about 57-87 ms, so easy requests go to a cheap model, and your gpt-5 call stays as the fallback.

Try it with $5 free credits: https://nace-demo.vercel.app/r/tk_demo_a1

Worth a look?

P.S. I''m working on a GTM project with Nace.',
NULL,
'[{"id":"e1","file":"gateway/route.py","line":42,"quote":"resp = completion(model=\"gpt-5\", messages=msgs)","url":"https://github.com/demo-org/llm-gateway/blob/main/gateway/route.py#L42","why_relevant":"single hard-coded model, no fallback"}]',
'[{"quote":"every request goes to gpt-5 with no fallback","source":"evidence:e1"},{"quote":"about 57-87 ms","source":"fact:router_latency"},{"quote":"$5 free credits","source":"fact:free_credits"}]',
'anthropic/claude-sonnet-5.5',0.0024,5200,'2026-12-07T06:00:00Z'),
 (2,'email',1,'invoice-bot: classify.py prompt',
'Hi Demo,

invoice-bot/classify.py#L18 asks an LLM to "respond with only one of" three labels and then parses the text. Drex returns a probability for each label in one pass (~171 ms), so there is nothing to parse. You could keep your current LLM as the fallback below 0.8 confidence.

$5 free credits: https://nace-demo.vercel.app/r/tk_demo_b2

P.S. I''m working on a GTM project with Nace.',
NULL,
'[{"id":"e1","file":"bot/classify.py","line":18,"quote":"Respond with only one of: invoice, receipt, other","url":"https://github.com/demo-user-2/invoice-bot/blob/main/bot/classify.py#L18","why_relevant":"LLM used as a 3-way classifier"}]',
'[{"quote":"\"respond with only one of\" three labels","source":"evidence:e1"},{"quote":"~171 ms","source":"fact:latency"},{"quote":"$5 free credits","source":"fact:free_credits"}]',
'anthropic/claude-sonnet-5.5',0.0022,4900,'2026-12-07T06:00:00Z'),
 (3,'github',2,NULL,
'Picking the next click from a screenshot is usually the slow step here. One option is a decision model that scores each candidate element in a single pass. Drex Max reports 0.790 on OSWorld-Verified.',
'https://github.com/demo-user-3/shop-agent/issues/7',
'[{"id":"e1","file":"agent/step.py","line":30,"quote":"page.screenshot()","url":"https://github.com/demo-user-3/shop-agent/blob/main/agent/step.py#L30","why_relevant":"screenshot to LLM per step"}]',
'[{"quote":"0.790 on OSWorld-Verified","source":"fact:osworld"}]',
'anthropic/claude-sonnet-5.5',0.0020,4300,'2026-12-07T06:00:00Z');

INSERT INTO events (lead_id,type,at) VALUES (3,'approved','2026-12-07T07:00:00Z');
INSERT INTO pipeline_runs (started_at,finished_at,stats,cost_usd) VALUES
 ('2026-12-07T06:00:00Z','2026-12-07T06:04:10Z','{"repos":4,"signals":6,"leads":4,"skipped":1,"drafted":3}',0.0111);
