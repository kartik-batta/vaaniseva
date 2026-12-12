import test from 'node:test'
import assert from 'node:assert/strict'
import {receiptDecision} from '../src/lib/offlineQueue.js'
const note={id:'original'}
test('only matching durable committed receipt deletes audio',()=>{
  for(const r of [null,{}, {id:'other',status:'saved',durable:true}, {id:'original',status:'unexpected'}]) assert.equal(receiptDecision(note,r),'retry')
  for(const status of ['processing','failed','needs_review']) assert.equal(receiptDecision(note,{id:'original',status,durable:true}),status)
  assert.equal(receiptDecision(note,{id:'original',status:'saved',durable:false,visit:{saved:true,confirmed_revision:'r'}}),'saved')
  assert.equal(receiptDecision(note,{id:'original',status:'saved',durable:true,visit:{saved:true}}),'saved')
  assert.equal(receiptDecision(note,{id:'original',status:'saved',durable:true,visit:{saved:true,confirmed_revision:'r'}}),'delete')
})
